from fastapi import FastAPI

app = FastAPI(title="Uptake")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
