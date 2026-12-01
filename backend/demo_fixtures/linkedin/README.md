# Synthetic demo fixtures (backend-owned)

Fictional records, not real people. They extend the LinkedIn agent's bundled mock fixtures
(`agents/linkedin-data/pathwise_linkedin/fixtures`, owned by the LinkedIn agent) so the offline
demo can show a second, non-software track:

- `Investment Banking Analyst` at `Goldman Sachs`: 3 synthetic USC alumni. One (`lena-synthetic`)
  has a 20-entry history, one undated role, research/teaching/ambassador roles, for layout checks.

They are only used when `PATHWISE_LINKEDIN_MODE=mock` (see `backend/demo_client.py`).
