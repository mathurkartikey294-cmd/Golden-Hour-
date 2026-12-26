"""FastAPI entrypoint stub.

Owner: Pushpit (T05). Feature endpoints are NOT implemented during bootstrap.
"""

from fastapi import FastAPI

app = FastAPI(title="Golden Hour API", version="0.1.0")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "data_mode": "SIMULATED"}
