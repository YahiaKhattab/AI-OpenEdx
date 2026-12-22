import os
from dotenv import load_dotenv

load_dotenv()

MONGODB_URI = os.getenv("MONGODB_URI")

PROVIDER_KEY_NAMES = (
    "GROQ_API_KEY",
    "GEMINI_API_KEY",
    "MISTRAL_API_KEY",
    "OPENROUTER_API_KEY",
    "CEREBRAS_API_KEY",
    "HF_TOKEN",
    "FIREWORKS_API_KEY",
)

if not MONGODB_URI:
    raise ValueError("Missing MONGODB_URI")

if not any(os.getenv(name) for name in PROVIDER_KEY_NAMES):
    raise ValueError(
        "At least one provider key is required: " + ", ".join(PROVIDER_KEY_NAMES)
    )
