# Neurova — Operating Theatre Co-Pilot

> **Neurova** is a silent AI co-pilot for the operating theatre. It builds a source-labelled, time-stamped record of an operation, answers questions about the patient and the plan, and drafts the operative note for clinician review.

**Status:** Hackathon prototype with synthetic patient context, local video playback/frame review, and an optional localhost camera pilot. Not a medical device, not clinically validated, and not for use in real patient care.

---

## Table of Contents

1. [Overview](#overview)
2. [Key Features](#key-features)
3. [Meet Neurova](#meet-neurova)
4. [How It Works](#how-it-works)
5. [Operating Modes](#operating-modes)
6. [Tech Stack](#tech-stack)
7. [Project Structure](#project-structure)
8. [Getting Started](#getting-started)
9. [Running the Demo](#running-the-demo)
10. [API Reference](#api-reference)
11. [Event Model and Safety Rules](#event-model-and-safety-rules)
12. [Edge Cases Handled](#edge-cases-handled)
13. [Testing](#testing)
14. [Prototype Limitations](#prototype-limitations)
15. [Roadmap](#roadmap)
16. [Privacy and Compliance](#privacy-and-compliance)
17. [License](#license)

---

## Overview

Surgical teams often write operative notes later from memory, patient data is scattered across systems, and details such as implant size, tourniquet time and blood loss are easy to miss.

Neurova addresses this without any wearable device or extra work for the surgeon:

- Loads patient and surgical-plan context from HIMS (synthetic JSON in this prototype).
- Records every event with a timestamp, a source, a confidence value and a review status.
- Lets the team ask Neurova questions during or after the case.
- Generates an editable operative note from **confirmed facts only**.

**Demo case:** Right Total Knee Replacement (synthetic patient, latex allergy, planned femoral size 4 and tibial size 3).

---

## Key Features

| Feature | Description |
|---|---|
| Patient context | Allergies, prior surgeries, planned implants, labs and team, each with a "last synced" time |
| Live timeline | Events appear in real time with source chips, confidence and status badges |
| Live video demo | Play a selected MP4/WebM while sampled frames are reviewed by the local model; timestamped review evidence is saved locally |
| Live camera pilot | Browser preview and chunked local recording run alongside rate-limited local-model frame review |
| Frame review | Flagged frames are stored separately and can be confirmed, edited or rejected by a clinician |
| Tourniquet timer | Derived from the start timestamp, so a page refresh never resets it |
| Implant tracker | Planned, opened and implanted are tracked separately |
| Conflict detection | Disagreeing sources (for example audio says size 4, scanner says size 5) are flagged, not guessed |
| Evidence drawer | Shows every source behind one event, plus edit history |
| Review queue | The clinician reviews only uncertain items (Accept, Edit, Reject, with keyboard shortcuts) |
| Operative note | Built from confirmed events, with "Not documented" for gaps and a Draft status until signed |
| Failure handling | Template-note fallback when the AI is offline; coverage-gap markers when video or audio drops |
| Quiet mode | Suppresses non-critical motion and pop-ups during critical phases |

---

## Meet Neurova

Neurova is the conversational and documentation assistant. It is deliberately constrained:

**Neurova does**
- Answer questions from retrieved patient data (allergy, prior surgery, planned implant, labs, tourniquet time).
- Show the source, status and last-updated time with every answer.
- Draft the operative note from confirmed events.
- Reply "Not documented in the available patient context" when information is missing.

**Neurova does not**
- Diagnose, prescribe or recommend treatment.
- Turn an AI observation into a confirmed fact.
- Sign or finalize any document.
- Invent timestamps, implant sizes, medications, blood loss or complications.

Example:

```text
Question: Is the patient allergic to anything?
Neurova:  Latex allergy recorded.
Source:   Synthetic HIMS allergy list
Status:   Imported (active)
Updated:  <last_synced>
```

Critical values (tourniquet duration, timestamps) are computed in code. The LLM is used only to phrase answers and draft the note, and its output passes through a validator.

---

## How It Works

```text
Selected MP4/WebM -> local ordered upload -> browser playback + sampled JPEG frames
                                                    |                |
                                                    |        OpenCV dedup -> bounded analysis queue
                                                    |                              |
                                                    +-> localhost FastAPI <- loopback Ollama
                                                               |
                                       review-required frame + video offset saved locally
                                                               |
                                           React timeline/review queue and chat
```

Video writes and local-model analysis use separate request paths; disk writes run off the API event loop. OpenCV suppresses near-identical frames and a bounded queue drops excess work instead of building latency. The chatbot does not wait on recording writes. Model response time depends on the local inference hardware and model.

---

## Operating Modes

Neurova adapts to existing theatre infrastructure, since not every OT has a usable camera.

| Mode | Inputs | Use case |
|---|---|---|
| 1. Documentation | HIMS, anaesthesia, implant scans, end-of-case review | OTs with no camera or microphone |
| 2. Audio-assisted | Mode 1 plus fixed room microphone | OTs with approved audio |
| 3. Procedure-video | Mode 1 plus read-only laparoscopic/endoscopic feed | Minimally invasive OTs |
| 4. Full observation | All of the above plus approved room cameras | Fully equipped OTs |

The prototype has a synthetic timeline, selected-video playback with live frame review, and an optional browser-camera pilot. RTSP ingestion, VideoDB, HIMS, microphone capture/transcription, and hospital deployment are not implemented.

---

## Tech Stack

| Layer | Technology |
|---|---|
| Frontend | React 18, Vite, custom CSS, Lucide |
| Live-capture backend | Python, FastAPI, Uvicorn |
| Frame processing | OpenCV and NumPy perceptual hash |
| Vision and chat model | Locally installed Ollama vision model (configurable) |
| Video and evidence storage | Local WebM/MP4 recording, JPEG evidence frames, JSONL review log |
| Tests | Python `unittest`; Vite production build |

---

## Project Structure

```text
src/
  App.jsx                    # Dashboard, timeline, chat, evidence review
  LiveVideoDemo.jsx          # Selected-video playback, sampled-frame client, local evidence
  LiveCapture.jsx            # Camera preview, local recording, sampled-frame client
  SyntheticEvidenceReplay.jsx
  WorkflowStages.jsx
  styles.css
backend/
  main.py                    # FastAPI, OpenCV dedup, local-model adapter, local session storage
  requirements.txt
  .env.example
  tests/test_live_pipeline.py
  data/                      # Runtime recordings and flagged evidence (git-ignored)
```

---

## Getting Started

### Prerequisites

- Node.js 20 or later
- Python 3.12 or later
- Git
- Ollama and a locally installed compatible vision model to use live frame analysis

### 1. Clone

```bash
git clone <your-repo-url> neurova
cd neurova
```

### 2. Frontend

```bash
npm install
npm run dev                      # Vite prints the local URL, usually http://localhost:5173
```

The synthetic interface runs without the live backend. To play a local video with frame review or start webcam capture, follow [Local On-Prem Synthetic Pilot](#local-on-prem-synthetic-pilot).

---

## Running the Demo

1. Run `npm run dev` and open the local Vite URL.
2. Explore the synthetic patient context, timeline, chat, and scripted evidence replay.
3. For video playback with local-model frame review, run the backend using the steps below and choose a synthetic/de-identified MP4 or WebM in **Media**.
4. Click **Start video + live agent**. The video is saved locally in ordered chunks, then plays while the local agent reviews sampled frames; the chatbot can be used during playback.
5. Review the timestamped, saved frames in the review queue. The webcam pilot is an optional separate path.

## Local On-Prem Synthetic Pilot

The Media tab supports selected MP4/WebM playback and an optional browser-camera capture. For video playback, the app first saves the chosen file to the local backend in ordered chunks, then plays it while sending sampled frames to a local Ollama vision model. The model may create timestamped **review-required observations**; it must not be used for surgical instructions or autonomous clinical decisions.

1. Install Ollama locally and obtain a vision model compatible with its `/api/chat` endpoint. For a synthetic development test, a small Ollama vision model such as `qwen2.5vl:3b` can be used if supported by your machine; this is not a clinically validated model. The prototype does not download models automatically.
2. From the repository root, configure the local model endpoint and name:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\python -m pip install -r backend\requirements.txt
   Copy-Item backend\.env.example backend\.env
   # Edit backend\.env and set NEUROVA_LOCAL_MODEL to the installed model name
   # Keep NEUROVA_LOCAL_MODEL_URL on 127.0.0.1 for this prototype
   .\.venv\Scripts\python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
   ```

3. In a second terminal, run the frontend with `npm run dev`, open the local Vite URL, and select **Media**.
4. Choose a synthetic/de-identified MP4 or WebM (up to 512 MB), then select **Start video + live agent**. The app verifies the local model, saves the recording under `backend/data/<session-id>/`, and starts playback with sampled-frame review. Use the chatbot while it plays.
5. Stop analysis or let playback finish. Only frames flagged for review are saved separately, with the video offset; the review queue opens the exact saved frame. Clinician decisions are recorded in the same session directory and restored after a backend restart.
6. To demonstrate laptop-camera capture instead, use the separate **Webcam capture** panel and grant camera permission. Audio is not captured.

The browser sends recording chunks and sampled JPEG frames to separate backend routes. Recording writes run off the API event loop; frame analysis uses a single bounded background queue. OpenCV perceptual hashing, a four-second minimum interval, and queue backpressure suppress repeated or excess frames. Chat uses a separate request path and does not wait on video-file writes. Inference depends on the local server and model capacity; no response-time guarantee is implied.

**Privacy and deployment boundary:** this adapter sends prompts and sampled frames only to a loopback Ollama endpoint and has no cloud-model fallback. It records browser video locally. Microphone/audio capture, RTSP/ONVIF, EHR/HIMS, authentication, role management, encryption-at-rest, retention controls, and clinical validation are not implemented. This remains a synthetic-data localhost prototype; do not use patient footage or expose the backend to a network. Hospital IT, privacy, clinical-safety, and regulatory review are mandatory before clinical deployment.

---

## API Reference

| Endpoint | Purpose |
|---|---|
| `GET /api/health` | Local-pilot backend and model configuration status |
| `GET /api/health/agent` | Make a minimal request to verify the configured local model |
| `POST /api/live-sessions` | Start a local video recording and frame-analysis session (`mime_type`: WebM or MP4) |
| `POST /api/live-sessions/{id}/chunks?sequence=N` | Persist an ordered recording chunk |
| `POST /api/live-sessions/{id}/frames` | Deduplicate and queue a sampled JPEG frame (optional `media_time_seconds` for video offsets) |
| `GET /api/live-sessions/{id}/events` | Read observations awaiting clinician review |
| `PATCH /api/live-sessions/{id}/events/{event}` | Persist a clinician confirmation or rejection |
| `POST /api/live-sessions/{id}/chat` | Ask the documentation assistant using unconfirmed observations |
| `POST /api/live-sessions/{id}/stop` | Finish the recording and drain the analysis worker |
| `GET /api/live-sessions/{id}/recording` | Download the locally saved recording |
| `GET /api/live-sessions/{id}/evidence/{event}` | View the saved frame for one observation |

---

## Event Model and Safety Rules

```json
{
  "id": "evt_001",
  "case_id": "CASE-001",
  "type": "tourniquet_applied",
  "description": "Tourniquet applied",
  "timestamp": "2026-11-28T09:12:08Z",
  "source": "audio",
  "confidence": 0.90,
  "status": "review_required",
  "payload": {},
  "evidence_ref": "audio-segment-17"
}
```

For the live-camera pilot, an observation includes an event ID, session ID, frame timestamp, model-generated description, `pending` review status, and an evidence-frame URL. Model confidence is not treated as a measured score.

**Live-pilot review statuses:** `pending`, `verified`, `rejected`

**Core rules**

- AI observations remain unconfirmed until a clinician reviews them.
- Live frame observations do not include a model confidence score.
- A clinician decision is appended to the session review log.
- The model is prompted not to diagnose, assess anatomy, judge correctness, or give procedural instructions.
- Missing or uncertain visual information must not be presented as a fact.

---

## Edge Cases Handled

- Repeated/near-identical sampled frames are skipped; excess work is dropped rather than queued without bound.
- Out-of-order recording chunks are rejected.
- Frame/model failures are reported in the capture UI and backend logs.
- Saved recordings, flagged frames, and clinician decisions survive a backend restart.
- The live agent cannot start until a local model name is configured and the Ollama endpoint responds.
- The review screen distinguishes model observations from clinician-confirmed records.

---

## Testing

```bash
# Build the frontend
npm run build
```

On Windows PowerShell, run the focused backend tests with:

```powershell
.\.venv\Scripts\python -m unittest backend.tests.test_live_pipeline
```

The backend tests cover agent readiness, ordered recording writes, duplicate-frame suppression, saved evidence, and persistence of clinician review decisions.

---

## Prototype Limitations

- Patient/procedure context remains synthetic; there is no HIMS integration or case-identity service.
- Live video review supports selected MP4/WebM files and an optional browser camera; there is no RTSP/camera gateway or VideoDB integration.
- Sampled frames and chat requests are sent only to the loopback local-model endpoint; full recordings are stored locally by default.
- The localhost pilot has no authentication, role management, encryption-at-rest, retention controls, or security certification.
- No clinical validation or regulatory clearance; not for use in real patient care.

---

## Roadmap

1. Real FHIR/HL7 integration with HIMS
2. PostgreSQL, authentication, role-based access
3. Edge deployment inside the OT with offline-first operation
4. Real video and audio models trained on approved, de-identified data
5. Fine-tuning Neurova on surgeon-approved notes, with governance
6. Specialty-specific templates, plus Hindi and Marathi interfaces
7. Pilot study with a partner hospital

---

## Privacy and Compliance

A real deployment would need role-based access, encryption in transit and at rest, immutable audit logs, defined retention for any audio or video, patient and staff notice, and approval from hospital administration, biomedical engineering, IT security and compliance. Indian deployments should also review the Digital Personal Data Protection Act, 2023 and applicable ABDM guidance. Do not use real patient data with this prototype.

---

## License

Choose a license before publishing (for example MIT) and add a `LICENSE` file.
