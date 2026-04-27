#!/usr/bin/env python3
"""
Jury Security Auditor — sharded codebase dispatch.
Per-file security extraction + compact batching to prevent prompt bloat timeouts.

Usage: jury-audit-files.py <system_prompt> <out_dir> <file1.py> [file2.py ...]
       JURY_SYNTH_MODEL=qwen3-coder-next:cloud \
         jury-audit-files.py \
           "Find security bugs; format: SEVERITY FILE:LINE DESC EXPLOIT FIX" \
           ~/.hermes/artifacts/jury/nexus-audit \
           ~/nexus/watcher/nexus_watcher/*.py

Output per batch: <out_dir>/batch-{n}-synthesis.txt
Final synthesis:   <out_dir>/final-synthesis.txt
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import List

JURY_BIN = Path.home() / "bin" / "jury-dispatch.py"

# Security-relevant tokens to extract (exact string match, case-sensitive for common APIs)
_SECURITY_TOKENS = frozenset({
    "subprocess", "shell=", "eval(", "exec(", "__import__(", "compile(",
    "os.system", "os.popen", "os.spawn", "os.exec", "os.environ",
    "pickle.load", "yaml.load", "yaml.unsafe", "json.loads",
    "sqlite", "execute(", "cursor(", "commit(", "PRAGMA",
    "SELECT", "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE",
    "urllib", "urlopen", "Request(", "build_opener",
    "requests.get", "requests.post", "requests.put", "requests.delete",
    "httpx.", "aiohttp.", "http.client",
    "socket.", "bind(", "connect(", "listen(",
    "open(", "read_text(", "write_text(", "write_bytes(", "mkdir(",
    "Path.glob", "Path.rglob", "os.path.join", "os.path.exists",
    "tempfile.", "mktemp(", "mkstemp(",
    "chmod(", "chown(", "os.rename", "os.replace", "os.remove", "os.unlink",
    "base64.b64decode", "marshal.loads", "ast.literal_eval",
    "deserializ", "unpickle",
    "getpass", "password", "api_key", "secret", "token",
    "PASSWORD", "PASSWD", "SECRET_KEY", "API_SECRET",
    "load_dotenv", ".env",
    "threading.Thread", "multiprocessing.", "asyncio.",
    "argparse", "sys.argv", "stdin", "input(", "raw_input",
    "debug=", "exc_info", "traceback",
    "logger.", "logging.", "print(",
    "randint(", "random.", "secrets.",
    "hashlib.", "md5(", "sha1(",
    "jwt.", "crypto", "cipher", "RSA", "AES", "fernet", "cryptography.",
    "assert ",
})

# Line prefixes that are always kept for structural context
_ALWAYS_KEEP_PREFIXES = ("import ", "from ", "class ", "def ", "@")

# Max lines per extracted snippet around each security hit
_SNIPPET_CONTEXT = 6  # lines before + after


def _extract(filepath: Path) -> str | None:
    """Return compact security-focused extraction of a Python file, or None if nothing relevant."""
    try:
        raw = filepath.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None
    lines = raw.splitlines()
    if not lines:
        return None

    keep = set()
    for n, line in enumerate(lines, 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # Structural context lines always kept
        if stripped.startswith(_ALWAYS_KEEP_PREFIXES):
            keep.add(n)
            continue
        # Security token match
        for tok in _SECURITY_TOKENS:
            if tok in line:
                # Capture surrounding context
                start = max(1, n - _SNIPPET_CONTEXT)
                end = min(len(lines), n + _SNIPPET_CONTEXT)
                for ctx in range(start, end + 1):
                    keep.add(ctx)
                break

    if not keep:
        return None

    # Build output with line numbers
    out_lines = [f"=== {filepath} (lines: {len(lines)}) ==="]
    last = -2
    for n in sorted(keep):
        if n > last + 1:
            out_lines.append("...")
        out_lines.append(f"{n:4}| {lines[n - 1].rstrip()}")
        last = n
    out_lines.append("")
    return "\n".join(out_lines)


def _batch_user(excerpts: list[str], system_ctx: str) -> tuple[str, str]:
    """Build user prompt body from file excerpts."""
    body = "\n".join(excerpts)
    return (f"{system_ctx}\n\nAudit these code excerpts.\n\n{body}",
            hashlib.sha256(body.encode()).hexdigest()[:10])


def _dispatch_jury(system: str, user: str, req_label: str,
                   timeout: int = 120, synth_timeout: int = 180) -> dict:
    """Call jury-dispatch.py for one batch; return parsed JSON or error dict."""
    cmd = ["python3", str(JURY_BIN), system, user, "--synthesize"]
    synth_model = os.environ.get("JURY_SYNTH_MODEL", "").strip()
    if not synth_model:
        raise RuntimeError("JURY_SYNTH_MODEL env var must be set")
    env = {
        **os.environ,
        "JURY_SYNTH_MODEL": synth_model,
        "JURY_TIMEOUT": str(timeout),
        "JURY_SYNTH_TIMEOUT": str(synth_timeout),
        "JURY_MAX_RETRIES": "2",
        "JURY_MAX_RESPONSE_BYTES": str(2 * 1024 * 1024),  # 2MB max
    }
    max_retries_env = int(os.environ.get("JURY_MAX_RETRIES", "2"))
    proc_timeout = (timeout + 64) * max_retries_env + synth_timeout + 60
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env,
                          timeout=proc_timeout)
    raw = proc.stdout.strip()
    if raw.startswith("{"):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass
    return {
        "error": True,
        "stderr": proc.stderr[:2000],
        "stdout_preview": raw[:2000],
    }


def _chunk_files(filepaths: List[Path], max_chars: int = 8000) -> tuple[list[list[Path]], dict[Path, str]]:
    """Group files so per-batch extracted text stays under max_chars. Returns (batches, cache)."""
    batches: list[list[Path]] = []
    current: list[Path] = []
    current_len = 0
    extracted_cache: dict[Path, str] = {}
    for fp in filepaths:
        extracted = _extract(fp)
        if not extracted:
            continue
        extracted_cache[fp] = extracted
        est = len(extracted)
        if current and current_len + est > max_chars:
            batches.append(current)
            current = []
            current_len = 0
        current.append(fp)
        current_len += est
    if current:
        batches.append(current)
    return batches, extracted_cache


def main() -> int:
    if len(sys.argv) < 4:
        print(f"Usage: {sys.argv[0]} <system_prompt> <out_dir> <file...>", file=sys.stderr)
        return 1

    system = sys.argv[1]
    out_dir = Path(sys.argv[2]).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    filepaths = [Path(p).expanduser().resolve() for p in sys.argv[3:]]

    # Extract + batch
    batches, extracted_cache = _chunk_files(filepaths, max_chars=8000)
    if not batches:
        print("[WARN] No security-relevant code found in any file.", file=sys.stderr)
        return 0

    print(f"[BATCH] {len(filepaths)} files -> {len(batches)} jury batches (max ~8KB per batch)")

    MAX_PARALLEL_BATCHES = int(os.environ.get("JURY_MAX_PARALLEL_BATCHES", "6"))

    # Dispatch batches in parallel (capped)
    batch_results: list[dict] = []
    with ThreadPoolExecutor(max_workers=min(len(batches), MAX_PARALLEL_BATCHES)) as ex:
        futures = {}
        for idx, batch in enumerate(batches):
            excerpts = [extracted_cache[fp] for fp in batch if fp in extracted_cache]
            if not excerpts:
                print(f"  [SKIP] batch-{idx}: no extractable content", file=sys.stderr)
                continue
            user, req_id = _batch_user(excerpts, system)
            label = f"batch-{idx}-{req_id}"
            fut = ex.submit(_dispatch_jury, system, user, label)
            futures[fut] = label

        for fut in as_completed(futures):
            label = futures[fut]
            try:
                result = fut.result(timeout=600)
            except Exception as e:
                result = {"error": True, "exception": str(e)}
            batch_results.append((label, result))
            # Persist raw batch result
            fpath = out_dir / f"{label}.json"
            fpath.write_text(json.dumps(result, indent=2), encoding="utf-8")
            synth = result.get("synthesis", "") if isinstance(result, dict) else ""
            if synth:
                (out_dir / f"{label}-synthesis.txt").write_text(str(synth), encoding="utf-8")
                ok = "OK"
            else:
                ok = "ERR"
            print(f"  [{ok}] {label}: jury={list(result.get('jury', {}).keys()) if isinstance(result, dict) else 'N/A'}")

    # Aggregate findings for final synthesis
    def _sanitize_batch_output(text: str) -> str:
        """Sanitize batch synthesis output before injecting into final synth."""
        text = unicodedata.normalize("NFKC", text)
        text = text.replace("---", "\u2014")  # prevent delimiter spoof
        return text

    all_findings: list[str] = []
    for label, data in batch_results:
        synth = data.get("synthesis", "") if isinstance(data, dict) else ""
        if synth:
            all_findings.append(f"--- {label} ---\n{_sanitize_batch_output(synth)}\n")
        else:
            err = data.get("exception", "") or data.get("stderr", "")[:500]
            all_findings.append(f"--- {label} (ERROR) ---\n{err}\n")

    if not all_findings:
        print("[DONE] No findings returned.")
        return 0

    # Final synthesis dispatch
    print(f"[SYNTH] Dispatching final synthesis on {len(all_findings)} batch outputs...")
    final_user = (
        "You are the final synthesizer. You will receive multiple jury-batch outputs for a codebase audit. "
        "Deduplicate overlapping findings. Rank by severity (CRITICAL > HIGH > MEDIUM > LOW > INFO). "
        "Produce a consolidated report:\n\n"
        + "\n".join(all_findings)
    )
    final = _dispatch_jury(
        "Consolidate and deduplicate security findings. Format: SEVERITY FILE:LINE DESCRIPTION EXPLOIT FIX",
        final_user,
        "final-synth",
        timeout=120,
        synth_timeout=300,
    )
    (out_dir / "final-synthesis.json").write_text(json.dumps(final, indent=2), encoding="utf-8")
    synth = final.get("synthesis", "") if isinstance(final, dict) else ""
    if synth:
        (out_dir / "final-synthesis.txt").write_text(str(synth), encoding="utf-8")
        # Print final report to stdout
        print("\n══════════════════════════════════════════════════════════════════")
        print("                FINAL JURY SYNTHESIS")
        print("══════════════════════════════════════════════════════════════════")
        print(synth)
        print("══════════════════════════════════════════════════════════════════")
    else:
        print("[SYNTH] Final synthesis returned no output.", file=sys.stderr)
        if isinstance(final, dict):
            print(final.get("stderr", "")[:2000], file=sys.stderr)
        return 1

    print(f"[DONE] All artifacts in {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
