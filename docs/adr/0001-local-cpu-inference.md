# 0001 — Local CPU inference with Ollama on the host

Status: accepted (2026-12-12)

## Context
The development machine is a laptop: i7-1355U, 16 GB RAM, no usable GPU. Measured with Ollama on
battery: `qwen3.5:4b` reads prompts at ~36 tok/s and generates ~7–8 tok/s; `qwen2.5` 7B is about
half that. No paid API may be required.

## Options
1. Ollama in Docker alongside the other services.
2. Ollama natively on the host; containers call `host.docker.internal:11434`.
3. A hosted API.

## Choice
Option 2, with `qwen3.5:4b` (thinking off) for generation and, initially, as judge. Generation,
judge and embeddings sit behind one provider interface so an OpenAI-compatible endpoint can be
configured instead. Compose gets an optional `ollama` profile for Linux machines.

## Trade-off
Running natively avoids Docker VM memory overhead, but the stack is not entirely inside compose on
Windows. A 4B model is weaker than 7B+ models; we accept it because latency per answer is already
40–70 s on this CPU. The judge choice is revisited by measurement (parse failures) in milestone 7.
