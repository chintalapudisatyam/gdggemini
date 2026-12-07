"""Entrypoint for running TripSplit locally or in production."""

import uvicorn
from app.config import PORT
from app.main import app  # noqa: F401

if __name__ == "__main__":
    uvicorn.run("app.main:app", host="0.0.0.0", port=PORT, reload=False)
