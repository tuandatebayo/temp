# Huan luyen phan tan ngan, du lieu tu sinh, dung cho ATP. Khong can tai mo hinh hay dataset.
#   torchrun --nproc-per-node=8 atp_train.py
import os, time, torch, torch.nn as nn, torch.distributed as dist
from torch.nn.parallel import DistributedDataParallel as DDP
STEPS, BATCH, SEQ = int(os.getenv("STEPS", 300)), int(os.getenv("BATCH", 32)), int(os.getenv("SEQ", 512))
DIM, LAYERS, VOCAB = int(os.getenv("DIM", 1024)), int(os.getenv("LAYERS", 12)), 1000
cuda = torch.cuda.is_available()
dist.init_process_group("nccl" if cuda else "gloo")
rank, world, local = dist.get_rank(), dist.get_world_size(), int(os.environ["LOCAL_RANK"])
dev = torch.device("cuda", local) if cuda else torch.device("cpu")
if cuda: torch.cuda.set_device(dev)
torch.manual_seed(0)
class Net(nn.Module):
    def __init__(s):
        super().__init__()
        s.emb = nn.Embedding(VOCAB, DIM)
        s.enc = nn.TransformerEncoder(nn.TransformerEncoderLayer(DIM, 16, 4 * DIM, 0.0, batch_first=True, norm_first=True), LAYERS, enable_nested_tensor=False)
        s.out = nn.Linear(DIM, VOCAB)
    def forward(s, x): return s.out(s.enc(s.emb(x)))
model = DDP(Net().to(dev), device_ids=[local] if cuda else None)
opt = torch.optim.AdamW(model.parameters(), lr=1e-4)
torch.manual_seed(1000 + rank)
if rank == 0: print(f"Bat dau: {world} GPU, {STEPS} buoc", flush=True)
t0, first = time.time(), None
for i in range(1, STEPS + 1):
    x = torch.randint(0, VOCAB, (BATCH, SEQ), device=dev)
    with torch.autocast(dev.type, dtype=torch.bfloat16):
        loss = nn.functional.cross_entropy(model(x).flatten(0, 1).float(), ((x * 7 + 3) % VOCAB).flatten())
    opt.zero_grad(); loss.backward(); opt.step()
    if i == 1 or i % max(1, STEPS // 10) == 0:
        l = loss.detach().clone(); dist.all_reduce(l); l = l.item() / world
        first = l if first is None else first
        if rank == 0: print(f"buoc {i:4d}  loss {l:.4f}", flush=True)
if rank == 0:
    ok = l < first and l == l
    print(f"KET QUA: {world} GPU, loss {first:.3f} -> {l:.3f}, {BATCH*SEQ*world*STEPS/(time.time()-t0):.0f} token/s -> {'DAT' if ok else 'KHONG DAT'}", flush=True)
dist.destroy_process_group()
