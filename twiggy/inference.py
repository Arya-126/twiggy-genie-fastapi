"""Constrained generation over real catalogue choices using a resident GGUF model."""

import asyncio
import json
import os
import threading
import time
from functools import lru_cache

MODEL_ID = "HuggingFaceTB/SmolLM2-135M-Instruct"
SERIAL = threading.Lock()


@lru_cache(maxsize=1)
def runtime(path):
    from llama_cpp import Llama

    return Llama(
        model_path=path,
        n_ctx=1024,
        n_batch=128,
        n_threads=2,
        n_threads_batch=2,
        use_mmap=True,
        verbose=False,
        seed=0,
    )


def infer(path, request, purpose, options):
    from llama_cpp import LlamaGrammar

    started = time.perf_counter()
    with SERIAL:
        model = runtime(path)
        # Delimit user data and bound the prompt in tokens, including non-Latin input.
        words = model.tokenize(request.encode(), add_bos=False)[:300]
        bounded = model.detokenize(words).decode(errors="ignore")
        choices = "\n".join(f"{i + 1}. {value}" for i, value in enumerate(options))
        prompt = (
            "<|im_start|>system\nYou help diners choose meals. Reply with the number of the best option."
            "<|im_end|>\n<|im_start|>user\nRequest: "
            + json.dumps(bounded, ensure_ascii=False)
            + "\n"
            + purpose
            + "\n"
            + choices
            + "<|im_end|>\n<|im_start|>assistant\n"
        )
        rules = "root ::= " + " | ".join(
            json.dumps(str(i + 1)) for i in range(len(options))
        )
        grammar = LlamaGrammar.from_string(rules, verbose=False)
        response = model.create_completion(
            prompt=prompt, max_tokens=1, temperature=0, grammar=grammar
        )
    choice = int(response["choices"][0]["text"].strip()) - 1
    if not 0 <= choice < len(options):
        raise ValueError("Unexpected model choice")
    usage = response["usage"]
    return choice, {
        "provider": "self-hosted llama.cpp",
        "model": MODEL_ID,
        "quantization": "Q4_K_M",
        "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": usage["completion_tokens"],
        "inference_ms": round(1000 * (time.perf_counter() - started), 1),
        "purpose": purpose,
        "selected": choice + 1,
        "option_count": len(options),
        "model_charge_usd": 0,
    }


async def select(text, purpose, options, emit):
    path = os.getenv("GENIE_GGUF")
    if not path:
        return 0
    choice, usage = await asyncio.to_thread(infer, path, text, purpose, options)
    await emit("model_usage", usage)
    return choice
