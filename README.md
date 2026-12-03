# Brandora AI — Conversational Commerce & WhatsApp Assistant

Intelligent conversational AI microservice built with **FastAPI**, **Python**, and **Groq LLMs** to power automated WhatsApp customer support, catalog discovery, and step-by-step order checkout for **Brandora**.

---

## Key Features

- **Context-Aware Natural Language Understanding:** Resolves multi-turn references, pronouns, and ordinal product selections ("عايزة أول منتج ظهر ده", "هاخد 2 منها") in Egyptian Arabic and English using conversation history and live store catalog context.
- **Guided Step-by-Step Checkout:** Collects customer details sequentially (**Name → Phone Number → Shipping Address**), supports live quantity/item edits, generates structured order summaries, and confirms orders directly against the backend.
- **Backend-Authoritative Grounding:** Enforces strict scope validation, live product/variant pricing checks, and inventory verification without hallucinating catalog items or prices.
- **Production-Ready Webhook & API Integration:** Built for seamless integration with the Brandora NestJS backend, Meta WhatsApp Cloud API, and Railway deployment.

---

## Project Structure

```text
brandora-ai/
├── app/
│   ├── chat/             # LLM conversation understanding, natural responder & cart state
│   ├── clients/          # Authenticated internal HTTP client for Brandora backend
│   ├── data/             # Catalog search, routing, history & retrieval logic
│   ├── pipeline/         # Evidence planner & OrderManager state machine
│   ├── prompts/          # System prompts & structured response templates
│   ├── providers/        # LLM provider integrations (Groq / OpenAI-compatible)
│   ├── schemas/          # Pydantic models for intents, order drafts & API contracts
│   ├── conversation_api.py
│   └── products_api.py
├── docs/                 # Architecture notes & validation reports
├── tests/                # Unit, regression & acceptance test suites
├── tools/                # E2E WhatsApp simulation & diagnostic scripts
├── main.py               # FastAPI application entrypoint
├── railway.json          # Railway deployment configuration
└── requirements.txt      # Production dependencies
```

---

## Quick Start (Local Development)

### 1. Clone & Setup Virtual Environment

```bash
git clone https://github.com/malkzidan/brandora-ai.git
cd brandora-ai

python -m venv .venv

# Windows PowerShell:
.venv\Scripts\Activate.ps1

# Linux/macOS:
source .venv/bin/activate
```

### 2. Install Dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure Environment Variables

Copy `.env.example` to `.env.local` and fill in your credentials:

```bash
cp .env.example .env.local
```

Key variables:

- `GROQ_API_KEY` — API key for Groq LLM inference.
- `BACKEND_BASE_URL` — Brandora NestJS backend URL (e.g., `http://127.0.0.1:3000`).
- `AI_SERVICE_TOKEN` — Shared internal authentication token.

### 4. Run the Service

```bash
python -m app.local --env-file .env.local
```

The API will be available at `http://127.0.0.1:8000` (interactive docs at `/docs`).

---

## Testing & Verification

Run automated unit and acceptance tests:

```bash
pytest
```

Run end-to-end WhatsApp conversation simulation:

```bash
python tools/e2e_whatsapp.py --backend http://127.0.0.1:3000 --business-id <BUSINESS_ID> --phone-number-id <META_PHONE_NUMBER_ID>
```
