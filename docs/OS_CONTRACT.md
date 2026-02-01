# Red OS Contract (v0)

This document defines the **stable external contract** and **core internal concepts** for Red OS.

**Repo root:** `/opt/red`  
**Primary API:** `http://127.0.0.1:7071` (local)  
**Scope:** OS runtime + approvals + execution surface (not a chatbot)

---

## 1. Identity and governance

Red OS is a **governed operating intelligence**.

### Invariants
- All actions are classified by side-effect risk.
- Destructive or security-sensitive actions require explicit approval.
- Every request produces an audit trail (events + receipts).
- Runtime state is not source of truth (do not commit it).

### Source of truth
- `core/` contains the immutable enforcement spine.
- `modules/` contains evolvable capabilities.
- `runtime/` contains local state, queues, logs, and caches.
- `identity.yaml` defines identity + mutation policy + governance stance.

---

## 2. Core objects

### 2.1 Request
A **Request** is the unit of user intent submitted to the OS.

**Fields (minimum):**
- `request_id` (string; unique)
- `action` (string; tool/action name)
- `params` (object; action parameters)
- `created_at` (timestamp)
- `status` (enum; see below)

### 2.2 Approval
An **Approval** is a gating object attached to a request when policy demands it.

**Fields (minimum):**
- `request_id`
- `approved` (bool)
- `approved_by` (optional; identity)
- `approved_at` (optional)
- `reason` (optional; policy explanation)

### 2.3 Receipt
A **Receipt** is the tamper-evident record of execution.

**Fields (minimum):**
- `request_id`
- `ok` (bool)
- `result` (object or string)
- `started_at` / `finished_at`
- `prev_hash` + `hash` (optional hash-chaining)

---

## 3. Status model

### Request status values
- `pending` — request created, not yet executed
- `awaiting_approval` — blocked by policy
- `approved` — approval granted, ready to execute
- `running` — executing
- `completed` — executed successfully
- `failed` — executed with error
- `denied` — rejected by policy or explicit denial

---

## 4. HTTP API (v1)

> Exact schemas may evolve, but endpoint meanings must not drift.

### 4.1 Health
- `GET /v1/health`
  - Returns: `{ "ok": true, "service": "red-api", ... }`

### 4.2 Execute (create request)
- `POST /v1/execute`
  - Body (example):
    ```json
    { "action": "shell", "params": { "cmd": "whoami" } }
    ```
  - Returns (example when approval required):
    ```json
    {
      "ok": false,
      "request_id": "…",
      "approved": false,
      "next": "/v1/approvals/<request_id>/approve"
    }
    ```
  - Behavior:
    - Creates a Request
    - If policy allows, executes immediately and returns receipt-ish response
    - If policy blocks, returns approval workflow pointer

### 4.3 Approvals queue
- `GET /v1/approvals/pending`
  - Returns pending approval items (request_id + action summary)

### 4.4 Approve request
- `POST /v1/approvals/{request_id}/approve`
  - Requires admin token header (implementation-defined)
  - Behavior:
    - Marks request approved
    - Triggers execution (sync or async depending on implementation)

### 4.5 (Recommended) Inspect approval
- `GET /v1/approvals/{request_id}`
  - Returns full request + policy reason + current status
  - This endpoint is recommended to reduce operator confusion.

---

## 5. Policy gates (v0)

Red OS classifies actions into:
- `read_only`
- `reversible`
- `destructive`

Policy should require approval when:
- action is destructive
- action touches credentials
- action executes arbitrary shell
- action targets external network systems
- action modifies core files or system configuration

---

## 6. Runtime state (non-source-of-truth)

The `runtime/` directory may include:
- `approvals_pending.json`
- `audit.log`
- intermediate artifacts

Rules:
- runtime files are allowed to be deleted and recreated
- runtime files must not be committed to Git
- Git remains the only source of truth for core logic

---

## 7. Naming + ports

- Red OS API listens on **7071** (current).
- Any future kernel/control-plane service must use a distinct port and explicit boundary.
- Do not silently change ports or endpoints without updating this contract.

---

## 8. Compatibility goals

Red OS must remain compatible with:
- distributed runners over Tailscale
- system runner (7777)
- UI runner (7778)
- audit + approvals pipeline
- future orchestration layers (graph execution)
