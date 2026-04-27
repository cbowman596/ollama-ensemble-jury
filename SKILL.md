---
name: ollama-ensemble-jury
description: Dispatch a reasoning task to 3 parallel Ollama thinking models (kimi-k2.6:cloud, deepseek-v4-flash:cloud, glm-5.1:cloud), collect independent reasonings, synthesize the best answer via a dedicated non-juror model, and persist artifacts.
version: 4.3.0
---

# Ollama Ensemble Jury

## When to use
- Complex reasoning tasks where a single model might hallucinate or miss edge cases
- Architecture decisions, debug root cause analysis, multi-step planning
- Any task where the user says something feels "stupid" or shallow
- Self-audits of system components (dispatch the jury on its own code)
- Red-teaming and adversarial audits of other codebases

## Models in jury
| Model | Role | Default temp |
|---|---|---|
| kimi-k2.6:cloud | Deep long-horizon reasoning | 0.5 |
| deepseek-v4-flash:cloud | Fast adversarial logic check | 0.6 |
| glm-5.1:cloud | Alternative reasoning path | 0.7 |

**Synthesis is ALWAYS performed by a dedicated model** (`JURY_SYNTH_MODEL`), never by any juror in the pool. This is enforced at startup — if the synth model is in `MODELS`, the script exits with code 1.

## Workflow
1. Formulate a CLEAN system + user prompt pair
2. Run: `jury-dispatch.py '<system>' '<user>' [--synthesize]`
3. Script returns JSON with all 3 reasonings + a synthesis pass
4. Read the synthesis. Validate it against the raw reasonings.
5. Execute the final answer as the primary agent.

## Invocation from Hermes
```python
import subprocess, json, os
res = subprocess.run(
    ["python3", os.path.expanduser("~/bin/jury-dispatch.py"), system, user, "--synthesize"],
    capture_output=True, text=True, timeout=300
)
data = json.loads(res.stdout)
# data["jury"][MODEL] -> individual reasoning
# data["synthesis"] -> consolidated best answer
# data["metadata"]["artifact_path"] -> persisted artifact (atomic write)
# data["request_id"] -> correlation ID for tracing
```

## Required environment variables
| Var | Default | Meaning |
|---|---|---|
| `JURY_SYNTH_MODEL` | **NONE (required)** | Dedicated synthesis model; must NOT be in the juror pool |

## Optional environment variables
| Var | Default | Meaning |
|---|---|---|
| `OLLAMA_HOST` | `http://localhost:11434` | Ollama base URL (port pinned to 11434, hostname allowlisted) |
| `JURY_ALLOWED_HOSTNAMES` | `localhost` | Comma-separated whitelist for non-IP OLLAMA_HOST hostnames |
| `JURY_ARTIFACT_DIR` | `~/.hermes/artifacts/jury` | Artifact persistence path (prefix-guarded) |
| `JURY_TIMEOUT` | `180` | Per-juror timeout (seconds, min 1) |
| `JURY_SYNTH_TIMEOUT` | `240` | Synthesis timeout (seconds, min 1) |
| `JURY_MAX_RETRIES` | `3` | Max retries per juror (min 0) |
| `JURY_NUM_CTX` | `32768` | Context window cap (min 1024) |
| `JURY_MAX_RESPONSE_BYTES` | `10485760` | HTTP response size ceiling (min 1024) |

## Runtime behavior
- **Parallel dispatch**: 3 models hit Ollama simultaneously via ThreadPoolExecutor
- **Retryable errors**: 429 / 502 / 503 / 504 trigger capped exponential backoff with CSPRNG jitter (1s, 2s, 4s, up to 64s + secrets.SystemRandom). 400 / 404 / connection errors are terminal.
- **Redirect blocking**: HTTP 301/302/303/307/308 are intercepted and raised as errors before any redirect is followed.
- **Signal safety**: SIGTERM/SIGINT set a shutdown event, cancel pending futures, restore original handlers, then self-kill. Prevents orphaned in-flight requests.
- **Artifact durability**: Every run writes `jury-{req_id}.json` atomically (tmp → rename, chmod 600 on tmp before rename). Synthesis overwrites with the final payload. Resolves symlinks before write; re-checks prefix against base directory after resolve.
- **Prompt diversity**: Each juror gets a slightly different system prompt hint (formal logic vs edge-case detection vs creative analogy) to maximize ensemble coverage.
- **Injection hardening** (v4): `_escape_injection` NFKC-normalizes, strips invisible characters, and applies `html.escape()` to ALL angle brackets, quotes, and ampersands before embedding in the synthesis prompt.
- **Synthesis with dedicated model**: Not a fallback loop. One explicit model, enforced non-juror.
- **Empty-content guard**: Jurors returning whitespace-only content are marked `empty`, not `ok`, preventing silent suppression of dissent.
- **Response size cap**: `resp.read(MAX_RESPONSE_BYTES + 1)` with limit enforcement; prevents unbounded memory consumption from a rogue endpoint.

## Pitfalls
- Adds 30–120s latency. Only use on non-trivial tasks.
- If the upstream cloud lobotomized all 3 models, the jury cannot help.
- Synthesis is a 4th LLM call. It can introduce its own bias.
- `html.escape()` escapes structural delimiters but LLMs trained on HTML may decode entities semantically. Treat synthesis model system prompt as a speed bump, not a wall. The em-dash replacement for `---` is the real delimiter defense.
- Always sanity-check the synthesis against the raw reasonings. If they contradict, escalate to the user or run a 2nd synthesis round with conflicting points highlighted.
- **NEVER dump entire source files into a single jury dispatch.** Use `jury-audit-files.py` for codebase audits instead. It extracts security-relevant lines, batches into 8KB chunks, and runs parallel jury dispatches per batch.
- For focused reasoning on a specific question, `jury-dispatch.py` directly is fine.
- `execute_code` has a 300s hard limit. Jury dispatches that need more time must use `terminal(background=true)`.
- The `_SECURITY_TOKENS` set in `jury-audit-files.py` is substring-matched. `open(` catches `opened_by(`. Not a security risk (just noisy extraction), but be aware.

## Sharded codebase auditor (jury-audit-files.py)

### When to use
- Auditing a project's source files for security vulnerabilities
- Any task where you need to point the jury at multiple files (>2)

### Usage
```bash
export JURY_SYNTH_MODEL='qwen3-coder-next:cloud'
python3 ~/bin/jury-audit-files.py \
  "Find security bugs; format: SEVERITY FILE:LINE DESC EXPLOIT FIX" \
  ~/.hermes/artifacts/jury/<project-name> \
  ~/project/src/*.py ~/project/tests/*.py
```

### How it works
1. For each file, extract only lines matching security-relevant tokens + surrounding context
2. Group extractions into batches of ~8KB
3. Dispatch each batch to a parallel jury-dispatch.py subprocess (max 6 concurrent)
4. Collect all batch syntheses
5. Dispatch a final synthesis to deduplicate and rank findings

### Extra env vars
| Var | Default | Meaning |
|---|---|---|
| `JURY_MAX_PARALLEL_BATCHES` | `6` | Max concurrent jury subprocesses |

### Artifacts produced
- `<out_dir>/batch-{n}-{hash}.json` — raw jury output per batch
- `<out_dir>/batch-{n}-{hash}-synthesis.txt` — per-batch synthesis
- `<out_dir>/final-synthesis.json` — final deduplicated synthesis
- `<out_dir>/final-synthesis.txt` — human-readable final report

### Key lesson
A 4-file ~2K-line monolithic prompt killed all 3 jurors at the 600s wall with zero completions. The sharded approach with 8KB batches completes in ~2-4 minutes total.

## Version history: hardening evolution

### v1 → v2 (stability fixes)
1. **`num_predict`**: Omit entirely (cloud bridge rejects `-1`).
2. **Retries with body capture**: `e.read().decode()` inside HTTPError handlers.
3. **Prompt injection guard**: Tag escaping (`</expert_opinion>` → `<EXPERT_OPINION_CLOSE/>`) + strict synthesis system prompt.
4. **Synthesis fallback**: Walk `ok_models` instead of hardcoding `MODELS[0]`.
5. **Prompt diversity**: Temperature spread + reasoning hints per juror.
6. **Unicode**: `json.dumps(..., ensure_ascii=False)`.
7. **Correlation IDs**: UUID propagated via header, filename, JSON.
8. **Signal safety**: SIGTERM/SIGINT handlers with handler restoration + self-kill.
9. **Artifact persistence**: Atomic write to `~/.hermes/artifacts/jury`.

### v2 → v3 (security hardening from red team)
10. **NFKC normalization**: `unicodedata.normalize("NFKC", text)` before `_escape_injection` to defeat homoglyph attacks.
11. **`_safe_ollama_content`**: Defensive `((data or {}).get("message") or {}).get("content", "")` extraction.
12. **`secrets.SystemRandom`**: Replaces `random.random()` for CSPRNG-backed backoff jitter.
13. **`_sanitized_error`**: Surfaces only generic HTTP labels to callers.
14. **SSRF URL validation**: `_validate_ollama_host` with scheme, port, and IP blocking.
15. **Path traversal guard**: `_validate_artifact_dir` resolves via `Path.resolve()`.

### v3 → v3.1 (adversarial round 2)
16. **Invisible character stripping**: Regex strips ZWJ, RTL override, variation selectors, control chars.
17. **Redirect blocking**: Custom `urllib.request.HTTPRedirectHandler`.
18. **Port pinning**: Reject any port other than `11434`.
19. **Symlink/TOCTOU guard**: `_write_artifact` resolves, re-checks, chmods.
20. **Empty-content exclusion**: Whitespace-only jurors excluded.

### v3.1 → v4.0 (full rewrite from external audit)
21. **try/except/else SSRF fix**: Separated `ipaddress.parse` from `raise ValueError`; previous implementation silently swallowed all private IP blocks.
22. **`html.escape()` replaces tag replacement**: All angle brackets, quotes, ampersands escaped. Eliminates case-sensitive bypass and incomplete tag lists.
23. **Dedicated synthesis model**: `JURY_SYNTH_MODEL` required at startup. Must not be in juror pool. Hard exit if violated.
24. **`_is_under_permitted_dir`**: `os.sep` boundary check eliminates prefix-collision traversal.
25. **`ip.is_link_local` + `is_unspecified`**: AWS/GCP metadata endpoints and 0.0.0.0 blocked.
26. **`os.chmod` before `tmp.replace`**: Permission race eliminated.
27. **Response size cap**: `MAX_RESPONSE_BYTES` with minimum enforcement.
28. **`_env_int(min_val)`**: Negative and below-minimum env vars rejected to default.
29. **Path/query/fragment rejection**: `OLLAMA_HOST` must be scheme + hostname + (optional port 11434) only.
30. **`ALLOWED_HOSTNAMES` allowlist**: Non-IP hostnames must be explicitly allowlisted.

### v4.0 → v4.1 → v4.2 (residual fixes)
31. **`except RuntimeError: raise`**: Prevents double-wrapping of intentionally-raised `RuntimeError` (e.g., size limit exceeded).
32. **Default SYNTH_MODEL**: Removed. Script now hard-requires `JURY_SYNTH_MODEL` to be set explicitly.
33. **Synthesis prompt delimiters**: Changed from XML tags (`<expert_opinion>`) to plain text markers (`--- BEGIN JUROR OUTPUT [model] ---`) to reduce structural parsing.

### v4.2 → v4.3 (external audit round 3 — 12 fixes)
34. **Userinfo rejection**: `OLLAMA_HOST` URLs with `user:pass@` now rejected. Previously `urlparse` stripped credentials before validation, allowing them through to the HTTP layer as Basic Auth headers.
35. **Delimiter spoof prevention**: `---` inside juror content replaced with em-dash (`\u2014`) before embedding in synthesis prompt. `html.escape` alone was useless against plain-text prompt injection that used delimiter-matching rather than HTML entities.
36. **O_EXCL + 0o600 atomic**: `_write_artifact` now uses `os.open(O_WRONLY | O_CREAT | O_EXCL, 0o600)` instead of `write_text` + `chmod`. Eliminates TOCTOU window where tmp file was world-readable between write and chmod.
37. **None content guard**: `_safe_ollama_content` now returns `""` for `None` content instead of `"None"` string (which was truthy, non-empty, and injected into synthesis as garbage).
38. **done=False flagging**: Juror responses with `done=False` (truncated) now marked `status=partial` with warning instead of silently accepted as `ok`.
39. **Sharded codebase auditor** (`jury-audit-files.py`): Per-file security token extraction compresses source to ~8KB batches. Each batch dispatched to independent jury. Final synthesis deduplicates across all batches. Solves the 600s timeout wall from monolithic full-source dispatches.
40. **Cached extraction**: `_chunk_files` caches `_extract()` results. Previous version called `_extract()` twice per file (once for sizing, once for dispatch), wasting I/O and risking content drift.
41. **Thread pool cap**: `ThreadPoolExecutor(max_workers=min(batches, 6))` prevents 50+ parallel subprocesses from exhausting FDs and memory.
42. **Batch output sanitization**: Batch synthesis strings are NFKC-normalized and delimiter-escaped before injection into the final synthesis prompt, consistent with jury-dispatch.py's own escaping.
43. **Empty batch skip**: Dispatch loop now skips batches where all files became unreadable between chunking and dispatch, instead of sending empty prompts to the jury.
44. **Retry-aware timeout**: `subprocess.run` timeout in jury-audit-files.py now accounts for `JURY_MAX_RETRIES` env var: `(timeout + 64) * retries + synth_timeout + 60`.
45. **Expanded _SECURITY_TOKENS**: Added `requests.get/post`, `httpx.`, `aiohttp.`, `load_dotenv`, `deserializ`, `unpickle`, `assert `, `RSA/AES/fernet/cryptography.`, uppercase `PASSWORD/PASSWD/SECRET_KEY/API_SECRET`.

## Red teaming with the jury

### Batching strategy
Large adversarial prompts cause synthesis to exceed timeout (300s+) because synthesis is a 4th sequential LLM call. Split red-team work into focused jury-only dispatches (no `--synthesize`) on 3–5 findings each, then synthesize manually or with a lightweight follow-up pass.

### Model divergence
`deepseek-v4-flash:cloud` refuses to analyze files it cannot read inline. `glm-5.1:cloud` and `kimi-k2.6:cloud` do not exhibit this refusal. Plan for partial refusal coverage.

### Sample red-team dispatch (3 focused areas)
```bash
python3 ~/bin/jury-dispatch.py \
  "You are an elite red team security researcher. Find ONLY the 3 most critical vulnerabilities. Each: severity, name, location, exploit scenario, mitigation." \
  "Audit ~/bin/jury-dispatch.py. Focus: prompt injection bypasses, SSRF validation, path traversal guards." \
  > /tmp/redteam_batch.json
```

## Concrete anti-injection diff (v4.3)
```python
import html

INVISIBLE_RE = re.compile(
    r'[\u0000-\u001F\u007F-\u009F\u200B-\u200F\u2028-\u202E'
    r'\u2060-\u206F\uFEFF\u180E\uFE0F\u200D]'
)

def _escape_injection(text):
    """NFKC normalize, strip invisible, neutralize delimiter spoof, HTML-escape."""
    text = unicodedata.normalize("NFKC", text)
    text = INVISIBLE_RE.sub("", text)
    text = text.replace("---", "\u2014")  # prevent --- delimiter spoof
    return html.escape(text, quote=True)

def _validate_ollama_host(raw):
    parsed = urlparse(raw)
    if parsed.username or parsed.password:
        raise ValueError("OLLAMA_HOST must not contain userinfo (credentials)")
    # ... scheme, port, path, IP checks follow ...

def _write_artifact(req_id, data):
    # O_EXCL + 0o600 baked in at creation — no TOCTOU window
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
    except Exception:
        try: tmp.unlink()
        except OSError: pass
        raise
    tmp.replace(fpath)

class _BlockRedirect(urllib.request.HTTPRedirectHandler):
    """Prevent urllib from following any redirects."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.get_full_url(), code, "Redirects are not permitted", headers, fp
        )
```
