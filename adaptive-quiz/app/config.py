import os
from dotenv import load_dotenv

from app.services.adaptation import DEFAULT_MASTERY_RULE, MASTERY_RULES

load_dotenv()

MONGODB_URI = os.getenv("MONGODB_URI")

# Shared with Open edX. Only requests that carry it are answered.
BACKEND_SECRET = os.getenv("BACKEND_SECRET", "").strip()

PROVIDER_KEY_NAMES = (
    "GROQ_API_KEY",
    "GEMINI_API_KEY",
    "MISTRAL_API_KEY",
    "OPENROUTER_API_KEY",
    "CEREBRAS_API_KEY",
    "HF_TOKEN",
    "FIREWORKS_API_KEY",
)

# "calibrated" is the default. "thesis" is the rule used in the thesis study.
MASTERY_RULE = os.getenv("MASTERY_RULE", "").strip().lower() or DEFAULT_MASTERY_RULE

if MASTERY_RULE not in MASTERY_RULES:
    raise ValueError(f"MASTERY_RULE must be one of: {', '.join(MASTERY_RULES)}")

if not MONGODB_URI:
    raise ValueError("Missing MONGODB_URI")

if len(BACKEND_SECRET) < 20:
    raise ValueError(
        "BACKEND_SECRET is missing from .env or shorter than 20 characters. "
        "tutor-plugin/adaptivequiz.yml creates one and says how to copy it."
    )

if not any(os.getenv(name) for name in PROVIDER_KEY_NAMES):
    raise ValueError(
        "At least one provider key is required: " + ", ".join(PROVIDER_KEY_NAMES)
    )
