# Qwen4-35B-A3B vs Qwen3.8-Flash-Next IQ3_XXS on this PC

Measured 2026-12-06 on an RTX 5070 Ti 16 GB (PCIe 4.0 x16, the board's limit), 64 GB RAM, Ryzen 9 3900X, Windows 11,
Strata v0.2.28 (engine 0.1.73 for Qwen3.8, q4-lite 0.1.75.1 for Qwen4), every model at 131072 tokens of context on
127.0.0.1:38181, one request at a time. WSL and Docker Desktop were stopped (45 GiB of RAM available).
Raw logs and reports: `bench/run2/`.

## Speed (`terminal/tools/strata_bench.py --long --runs 3`, median)

| | Qwen3.8 IQ3_XXS | Qwen4 Balanced | Qwen4 Compact |
|---|---|---|---|
| Chat decode (tok/s) | 62.0 | 14.6 | **161.7** |
| Chat first token (s) | 0.63 | 0.51 | **0.13** |
| 4K prompt (tok/s) | 2,291 | 155 | **3,851** |
| 16K prompt (tok/s) | 3,657 | 175 | **3,752** |
| 32K prompt, first token (s) | 8.75 | 175.9 | **8.73** |
| Agent turn decode (tok/s) | 63.9 | 14.2 | **161.7** |

## Correctness (`tools/local_compare.py`, thinking on, 11 automatically graded tasks + ~111K-token needle)

| | Qwen3.8 IQ3_XXS | Qwen4 Balanced | Qwen4 Compact |
|---|---|---|---|
| Tasks passed | **11/11** | **11/11** | 9/11 |
| 111K-token needle | pass, 32 s | pass, 602 s | pass, 34 s |

Compact's two failures are real: in `merge_intervals` and `topo_sort` it wrote `list[list[int])` (a dropped bracket),
so the code does not compile. Its `probability` answer was right (`\frac{2}{9}`); the grader first missed the LaTeX
form and it is counted as a pass here. Eleven tasks are a small sample; the model card's agreement with the full
model is 96.8% (Balanced) and 89.3% (Compact).

## Why Balanced is slow here

Balanced (22.6 GB) does not fit 16 GB: the engine keeps 5,097 of 10,240 experts (10.2 GiB) on the card and 5,143
(8.0 GiB) in pinned RAM, and halves its prefill chunk to 256 tokens. Every prompt chunk then waits on the PCIe 4.0
link. The 12 GB RTX 5070 in the v0.2.28 release notes measured 29 tok/s decode and 416 tok/s at 16K on Balanced;
this board's PCIe 4.0 (the card supports 5.0) is the likely difference.

## RAM matters for Qwen3.8

With WSL/Docker holding about 32 GB, Qwen3.8 kept only 8.67 GiB of its experts in RAM and read the rest from the SSD:
10.1 tok/s decode and 1,066 tok/s at 16K, against 62.0 and 3,657 with the RAM free. Balanced's PLE Q8 table also
failed to lock in RAM then (Windows error 1455).

## Qwen4 Compact tuning and UD-Q4_K_XL (2026-12-07)

Measured 2026-12-07 on the same PC (RTX 5070 Ti 16 GB, 64 GB RAM), WSL and Docker stopped, one model at a time, every
model at 131072 tokens on 127.0.0.1:38181, q4_lite engine 0.1.76 (setup updated it from 0.1.75.1 while installing
UD-Q4_K_XL; Compact runs on it too). Script: `bench/run3.sh`; results in `bench/run3/`. A first run while the
UD-Q4_K_XL download was still going (`bench/run3-during-download/`) is not used.

| | Compact, 3 slots (current) | Compact, 2 slots | UD-Q4_K_XL |
| --- | --- | --- | --- |
| Chat decode (tok/s) | 142.0 | 154.9 | **157.5** |
| Agent turn decode (tok/s) | 157.3 | 161.3 | **193.6** |
| 4K / 16K / 32K prompt (tok/s) | 3,661 / 3,540 / 3,513 | 3,645 / 3,536 / 3,505 | **5,149 / 5,818 / 5,950** |
| 111K needle prompt (tok/s) | 3,151 | 3,168 | **5,018** |
| 2 clients at once, total (tok/s) | 83.2 | 81.6 | **118.6** |
| Chat first token (s) | **0.13** | 0.13 | 0.38 |
| Checked tasks | 8/11 | 8/11 | **10/11** |
| 111K needle | pass | pass | pass |
| VRAM used, loaded | 15.3 GB | 14.9 GB | 14.8 GB |
| RAM free, loaded | 18.4 GB | 19.8 GB | 7.8 GB |
| Pictures | not available on Compact | not available | yes, on the CPU |
| Disk | ~32 GB (with its PLE) | same files | ~63 GB |

- Two slots instead of three gives Compact no measurable gain: the chat decode ranges overlap (135-188 against
  137-188 tok/s) and the prompt speeds are equal. The current Compact config stays.
- UD-Q4_K_XL (Unsloth's GGUF, a native build of the `qwen4-35b-a3b` family in setup) is better on every measure but
  the first token of a short chat and RAM. Its expert cache hit 90.5-93.6 % per answer (server log). It serves one
  request at a time (the second is queued); 2 clients still get more in total than Compact.
- Pictures on the CPU: a 320x160 PNG with "STRATA 742" and a red circle was answered in 0.9 s with
  "STRATA 742, a red circle."
- Not measured: UD-Q4_K_XL with WSL/Docker running (only 7.8 GB of RAM stays free with it loaded).

## Qwen3.8 IQ3_XXS against Qwen4 UD-Q4_K_XL (2026-12-07)

Same PC and conditions as above (`bench/run4.sh`, results in `bench/run3/`). The 11 checked tasks ran with three
sampling seeds per model (1234, 7, 42; `tools/local_compare.py --seed`), so each model gave 33 checked answers.

| | Qwen3.8 IQ3_XXS | Qwen4 UD-Q4_K_XL |
| --- | --- | --- |
| Checked answers passed | **32/33** (missed code-bugfix once) | 31/33 (missed probability twice) |
| 111K needle | pass | pass |
| Decode, real requests (tok/s, server log) | 48-75 | 124-193 |
| Chat / agent decode, speed suite (tok/s) | 62.0 / 63.9 (2026-12-06) | **157.5 / 193.6** |
| 4K / 16K / 32K prompt (tok/s) | 2,291 / 3,657 / 3,688 (2026-12-06) | **5,149 / 5,818 / 5,950** |
| 2 clients at once, total (tok/s) | 30.3 | **118.6** |
| RAM free, loaded | 3.3 GB | **7.8 GB** |
| VRAM used, loaded | 14.4 GB | 14.8 GB |
| Pictures | no | **yes, on the CPU** |
| Disk | 73 GB | 63 GB |

- Today's Qwen3.8 speed-suite run measured only 35.3 tok/s chat decode and 1,075 / 1,902 / 2,211 tok/s prompts,
  while its own answer-checked requests an hour later ran at 48-75 tok/s, as on 2026-12-06. That run is treated as
  an outlier (cause not found); the table uses the 2026-12-06 speed suite for Qwen3.8.
- On this suite the two models are equal in quality within one answer; UD-Q4_K_XL is 2.5-3 times faster, reads its
  prompts faster, leaves more RAM free and reads pictures. The suite is small (11 tasks); harder or longer tasks
  were not compared.
