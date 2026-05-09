import json
import os
from pathlib import Path

from shared.schemas import ParsedEmail

def load_fixture(gmail_message_id: str) -> ParsedEmail:
    """Load a Phase 1 JSON fixture as a ParsedEmail."""
    # In docker, it's mounted to /fixtures/emails/
    # Locally, it's at fixtures/emails/
    base_dir = os.environ.get("FIXTURES_DIR", "fixtures/emails")
    path = Path(base_dir) / f"{gmail_message_id}.json"
    
    if not path.exists():
        raise FileNotFoundError(f"Fixture {path} not found")
        
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
        
    return ParsedEmail(**data)
