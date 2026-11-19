"""Make saved TorchMetrics metadata portable to CPU-only EC2 inference."""
from __future__ import annotations

import os
from pathlib import Path

import torch
from torchmetrics import Metric


ROOT = Path(__file__).resolve().parents[2]
CHECKPOINTS = (
    ROOT / "models" / "tft_1h",
    ROOT / "models" / "tft_1d",
    ROOT / "models" / "tft_1w_future_weather",
)


def main() -> None:
    changed = 0
    for directory in CHECKPOINTS:
        for path in directory.glob("best-*.ckpt"):
            checkpoint = torch.load(path, map_location="cpu", weights_only=False)
            hyper_parameters = checkpoint.get("hyper_parameters", {})
            seen: set[int] = set()
            for value in hyper_parameters.values():
                if isinstance(value, torch.nn.Module):
                    for module in value.modules():
                        if isinstance(module, Metric) and id(module) not in seen:
                            seen.add(id(module))
                            if module._device.type != "cpu":
                                module._device = torch.device("cpu")
                                changed += 1
            if not seen:
                continue
            temporary = path.with_name(path.name + ".cpu.tmp")
            try:
                torch.save(checkpoint, temporary)
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
    print(f"CPU-normalized {changed} TorchMetrics device reference(s).", flush=True)


if __name__ == "__main__":
    main()
