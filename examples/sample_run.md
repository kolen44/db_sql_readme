# Sample run

Transcript of the three example questions from the brief, run end-to-end
against a fixture database anchored to 2026-08-12 (seed=42, see
`scripts/generate_sample_run.py`) — not the live `data/hotel.db`, whose dates
track real current time so the CLI demo never goes stale. The natural-
language understanding step uses a fixed stand-in response instead of a
live model call, so this file is reproducible without an API key.
Everything from intent validation onward is the real, unmocked pipeline.

## "Show me all unanswered conversations from the last 7 days"

**Query intent (produced by the LLM):**
```json
{
  "query_type": "list_conversations",
  "filters": [
    {
      "type": "awaiting_reply",
      "value": true
    },
    {
      "type": "date_range",
      "field": "conversation_created_at",
      "relative": "last_7_days",
      "from_date": null,
      "to_date": null
    }
  ],
  "order_by": "created_at_desc",
  "limit": 50
}
```

**Generated SQL (produced by the deterministic transpiler):**
```sql
SELECT c.id, c.guest_name, c.channel, c.created_at, c.status FROM conversations c WHERE (
        EXISTS (SELECT 1 FROM messages m_in
                WHERE m_in.conversation_id = c.id AND m_in.direction = 'inbound')
        AND NOT EXISTS (
            SELECT 1 FROM messages m_out
            WHERE m_out.conversation_id = c.id
              AND m_out.direction = 'outbound'
              AND m_out.sent_at > (
                  SELECT MAX(m_last_in.sent_at) FROM messages m_last_in
                  WHERE m_last_in.conversation_id = c.id
                    AND m_last_in.direction = 'inbound'
              )
        )
    ) AND c.created_at >= ? AND c.created_at < ? ORDER BY c.created_at DESC LIMIT ?
```
params: `('2026-08-06', '2026-08-13', 50)`

**Result (5 row(s)):**
```json
[
  {
    "id": 3,
    "guest_name": "Aiko Tanaka",
    "channel": "web_chat",
    "created_at": "2026-08-11T06:00:00",
    "status": "pending"
  },
  {
    "id": 45,
    "guest_name": "Sofia Rossi",
    "channel": "email",
    "created_at": "2026-08-11T03:00:00",
    "status": "open"
  },
  {
    "id": 1,
    "guest_name": "Maria Gonzalez",
    "channel": "whatsapp",
    "created_at": "2026-08-10T08:00:00",
    "status": "open"
  },
  {
    "id": 2,
    "guest_name": "James Whitfield",
    "channel": "email",
    "created_at": "2026-08-07T05:00:00",
    "status": "open"
  },
  {
    "id": 29,
    "guest_name": "Aiko Tanaka",
    "channel": "web_chat",
    "created_at": "2026-08-06T08:00:00",
    "status": "closed"
  }
]
```

## "How many messages did we send vs receive this month?"

**Query intent (produced by the LLM):**
```json
{
  "query_type": "message_volume",
  "date_filter": {
    "type": "date_range",
    "field": "message_sent_at",
    "relative": "this_month",
    "from_date": null,
    "to_date": null
  }
}
```

**Generated SQL (produced by the deterministic transpiler):**
```sql
SELECT direction, COUNT(*) AS message_count FROM messages WHERE sent_at >= ? AND sent_at < ? GROUP BY direction
```
params: `('2026-08-01', '2026-08-13')`

**Result (2 row(s)):**
```json
[
  {
    "direction": "inbound",
    "message_count": 20
  },
  {
    "direction": "outbound",
    "message_count": 12
  }
]
```

## "Find conversations tagged 'complaint' where the guest mentioned breakfast"

**Query intent (produced by the LLM):**
```json
{
  "query_type": "list_conversations",
  "filters": [
    {
      "type": "has_tag",
      "label": "complaint"
    },
    {
      "type": "message_contains",
      "text": "breakfast",
      "direction": null
    }
  ],
  "order_by": "created_at_desc",
  "limit": 50
}
```

**Generated SQL (produced by the deterministic transpiler):**
```sql
SELECT c.id, c.guest_name, c.channel, c.created_at, c.status FROM conversations c WHERE EXISTS (SELECT 1 FROM tags t WHERE t.conversation_id = c.id AND LOWER(t.label) = ?) AND EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id AND m.body LIKE ? ESCAPE '\') ORDER BY c.created_at DESC LIMIT ?
```
params: `('complaint', '%breakfast%', 50)`

**Result (6 row(s)):**
```json
[
  {
    "id": 29,
    "guest_name": "Aiko Tanaka",
    "channel": "web_chat",
    "created_at": "2026-08-06T08:00:00",
    "status": "closed"
  },
  {
    "id": 44,
    "guest_name": "Grace Mensah",
    "channel": "email",
    "created_at": "2026-08-02T06:00:00",
    "status": "pending"
  },
  {
    "id": 5,
    "guest_name": "Fatima Al-Sayed",
    "channel": "email",
    "created_at": "2026-08-02T03:00:00",
    "status": "pending"
  },
  {
    "id": 21,
    "guest_name": "Sofia Rossi",
    "channel": "email",
    "created_at": "2026-07-27T15:00:00",
    "status": "open"
  },
  {
    "id": 6,
    "guest_name": "Noah Bergström",
    "channel": "web_chat",
    "created_at": "2026-07-23T06:00:00",
    "status": "closed"
  },
  {
    "id": 17,
    "guest_name": "James Whitfield",
    "channel": "whatsapp",
    "created_at": "2026-07-03T04:00:00",
    "status": "open"
  }
]
```
