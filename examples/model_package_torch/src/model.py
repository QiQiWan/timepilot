"""PyTorch MLP adapter. The runtime image must provide a compatible torch build."""

import torch
from torch import nn


class _MLP(nn.Module):
    def __init__(self):
        super().__init__()
        self.network = nn.Sequential(nn.Linear(1, 8), nn.Tanh(), nn.Linear(8, 1))

    def forward(self, values):
        return self.network(values)


class Predictor:
    def load(self, context):
        self.device = torch.device(context.device)
        self.model = _MLP().to(self.device)
        state = torch.load(context.artifact("mlp_state.pt"), map_location=self.device, weights_only=True)
        self.model.load_state_dict(state, strict=True)
        self.model.eval()

    @torch.inference_mode()
    def predict(self, batch, context):
        values = torch.as_tensor(batch.features["x"], dtype=torch.float32, device=self.device).reshape(-1, 1)
        prediction = self.model(values).reshape(-1).detach().cpu().tolist()
        return {"predictions": prediction, "metadata": {"framework": "pytorch", "device": str(self.device)}}

    def health(self):
        return {"ready": hasattr(self, "model") and not self.model.training}

    def close(self):
        if hasattr(self, "model"):
            del self.model
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
