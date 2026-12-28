import torch

assert torch.cuda.is_available()
x = torch.arange(8, device="cuda", dtype=torch.float32)
y = (x * 2).sum().item()
assert y == 56.0
print("cuda", torch.cuda.get_device_name(0), y)
