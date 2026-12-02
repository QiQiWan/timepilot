"""Runnable pure-Python regression adapter used by Model Hub acceptance."""


class Predictor:
    def load(self, context):
        self.offset = float(context.config.get("offset", 1.0))

    def predict(self, batch, context):
        values = batch.features["x"]
        return {
            "predictions": [float(value) * 2.0 + self.offset for value in values],
            "metadata": {"device": context.device, "model": context.model_id},
        }

    def health(self):
        return {"ready": True}

    def close(self):
        self.offset = 0.0
