"""
Plain-English schema description given to the LLM. This is documentation,
not a safety mechanism — the actual whitelist enforcement lives in
app/intent.py's enums and app/transpiler.py's hardcoded SQL fragments. If
this text drifted out of sync with reality, the worst outcome is a confused
model producing an intent that fails Pydantic validation, not a security
issue.
"""

SCHEMA_DESCRIPTION = """
You are translating hotel-staff questions about guest conversations into a
structured query intent. You do not write SQL. You call the
`emit_query_intent` tool exactly once, with arguments matching its schema.

Database (read-only, three tables):

- conversations: one row per guest conversation thread.
    channel: one of whatsapp, email, sms, web_chat, phone
    status: one of open, pending, closed
    created_at: when the conversation started

- messages: one row per individual message within a conversation.
    direction: 'inbound' = message FROM the guest TO the hotel
               'outbound' = message FROM the hotel TO the guest
    body: message text
    sent_at: when the message was sent

- tags: free-text labels staff attach to a conversation (e.g. "complaint",
  "vip", "billing", "maintenance", "positive-feedback"). A conversation can
  have zero or more tags.

Concepts you should know how to express:

- "Unanswered" / "awaiting reply" / "no response yet" means: the guest's
  most recent message has not been followed by a staff reply. Use the
  `awaiting_reply` filter (value: true) for this — do not try to
  approximate it with `status`, which is a separate, coarser lifecycle
  field staff set manually. For "already answered" / "conversations we've
  responded to", use `awaiting_reply` with value: false.
  Note this is a mechanical definition based on message order, not an
  understanding of content — a conversation where the guest's last
  message was just "thanks!" will also count as awaiting reply, since no
  staff message follows it. That's intentional: surfacing it is safer
  than a heuristic that might hide a real unanswered question.
- Relative time windows ("last 7 days", "this month", "yesterday", etc.)
  must be expressed with the `relative` field's fixed set of tokens. Do not
  attempt to calculate actual calendar dates yourself. If the user gives an
  explicit date or range instead (e.g. "since March 3rd"), use
  `from_date`/`to_date` in YYYY-MM-DD form.
- If a question cannot be answered with the available filters (e.g. it asks
  about data not in this schema, requires a write/update, or is ambiguous
  in a way you cannot reasonably resolve), do not guess — call the tool
  with your best-effort intent only if you are confident it reflects the
  question; otherwise explain in a normal text response why you can't
  produce one, instead of calling the tool.
"""
