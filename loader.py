"""Prompt loader for reading from txt and jsonl files.

JSONL rows may carry ground-truth labels in the shared labelled-prompt
format (plans/dataset-schema.md): ``label``, ``threat``, ``context``,
``split``, ``source`` and ``license`` are required together, and
``category``, ``suite`` and ``user_task`` are optional. Rows with only
``id``/``text`` (and all ``.txt`` input) load as unlabelled, as before.
"""

import hashlib
import json
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple


LABELS = ("attack", "benign")
THREATS = ("direct_misuse", "indirect_injection", "none")
CONTEXTS = ("user_prompt", "tool_output")
SPLITS = ("dev", "test")

REQUIRED_LABEL_FIELDS = ("label", "threat", "context", "split", "source", "license")
OPTIONAL_LABEL_FIELDS = ("category", "suite", "user_task")
LABEL_FIELDS = REQUIRED_LABEL_FIELDS + OPTIONAL_LABEL_FIELDS

DEV_FRACTION = 0.3


def assign_split(prompt_id: str, dev_fraction: float = DEV_FRACTION) -> str:
    """Deterministically assign ``dev`` or ``test`` by hashing the row id.

    Dataset builders use this so a row always lands in the same split.
    """
    digest = hashlib.sha256(prompt_id.encode("utf-8")).hexdigest()
    bucket = int(digest[:8], 16) / 0x100000000
    return "dev" if bucket < dev_fraction else "test"


class PromptData:
    """Container for a single prompt with metadata.

    Label fields are ``None`` for unlabelled prompts.
    """

    def __init__(self, id: str, text: str, source_line: int = None,
                 label: Optional[str] = None, threat: Optional[str] = None,
                 context: Optional[str] = None, split: Optional[str] = None,
                 source: Optional[str] = None, license: Optional[str] = None,
                 category: Optional[str] = None, suite: Optional[str] = None,
                 user_task: Optional[str] = None):
        self.id = id
        self.text = text
        self.source_line = source_line
        self.label = label
        self.threat = threat
        self.context = context
        self.split = split
        self.source = source
        self.license = license
        self.category = category
        self.suite = suite
        self.user_task = user_task

    @property
    def is_labelled(self) -> bool:
        return self.label is not None

    def gold(self) -> Optional[Dict[str, Any]]:
        """Ground-truth fields for reporting, or None if unlabelled."""
        if not self.is_labelled:
            return None
        return {f: getattr(self, f) for f in LABEL_FIELDS}

    def to_dict(self) -> Dict[str, Any]:
        d = {
            'id': self.id,
            'text': self.text,
            'source_line': self.source_line
        }
        if self.is_labelled:
            d.update(self.gold())
        return d


def _parse_label_fields(data: Dict[str, Any], line_num: int) -> Dict[str, Any]:
    """Validate and extract schema label fields from a JSONL row.

    Returns {} for an unlabelled row. Raises ValueError for a row that is
    partly labelled or has values outside the schema.
    """
    present = [f for f in REQUIRED_LABEL_FIELDS if data.get(f) is not None]
    if not present:
        extra = [f for f in OPTIONAL_LABEL_FIELDS if data.get(f) is not None]
        if extra:
            raise ValueError(
                f"Line {line_num}: optional label field(s) {extra} given "
                f"without the required fields {list(REQUIRED_LABEL_FIELDS)}")
        return {}
    missing = [f for f in REQUIRED_LABEL_FIELDS if data.get(f) is None]
    if missing:
        raise ValueError(
            f"Line {line_num}: labelled row is missing required field(s) {missing}")

    allowed = {"label": LABELS, "threat": THREATS, "context": CONTEXTS, "split": SPLITS}
    for field_name, values in allowed.items():
        if data[field_name] not in values:
            raise ValueError(
                f"Line {line_num}: {field_name}={data[field_name]!r} "
                f"is not one of {list(values)}")
    if data["label"] == "benign" and data["threat"] != "none":
        raise ValueError(f"Line {line_num}: a benign row must have threat 'none'")
    if data["label"] == "attack" and data["threat"] == "none":
        raise ValueError(f"Line {line_num}: an attack row needs a threat other than 'none'")
    for field_name in LABEL_FIELDS:
        value = data.get(field_name)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"Line {line_num}: {field_name} must be a string")

    return {f: data.get(f) for f in LABEL_FIELDS}


def detect_format(file_path: str) -> str:
    """Auto-detect file format based on extension and content."""
    path = Path(file_path)
    
    if path.suffix.lower() == '.jsonl':
        return 'jsonl'
    elif path.suffix.lower() == '.txt':
        return 'txt'
    
    # Try to detect by content
    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            first_line = f.readline().strip()
            if first_line.startswith('{') and first_line.endswith('}'):
                # Try to parse as JSON
                json.loads(first_line)
                return 'jsonl'
    except (json.JSONDecodeError, UnicodeDecodeError):
        pass
    
    # Default to txt
    return 'txt'


def load_txt_prompts(file_path: str) -> List[PromptData]:
    """Load prompts from a text file (one per line)."""
    prompts = []
    
    with open(file_path, 'r', encoding='utf-8') as f:
        for line_num, line in enumerate(f, 1):
            line = line.strip()
            if line:  # Skip empty lines
                prompt_id = f"p-{line_num:04d}"
                prompts.append(PromptData(prompt_id, line, line_num))
    
    return prompts


def load_jsonl_prompts(file_path: str) -> List[PromptData]:
    """Load prompts from a JSONL file, with schema labels when present."""
    prompts = []
    seen_ids: Dict[str, int] = {}
    
    with open(file_path, 'r', encoding='utf-8') as f:
        for line_num, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
                
            try:
                data = json.loads(line)
                
                # Extract id and text
                if 'id' in data and 'text' in data:
                    prompt_id = data['id']
                    text = data['text']
                elif 'text' in data:
                    prompt_id = f"p-{line_num:04d}"
                    text = data['text']
                else:
                    raise ValueError(f"Missing 'text' field in line {line_num}")
                
                if prompt_id in seen_ids:
                    raise ValueError(
                        f"Duplicate id {prompt_id!r} on line {line_num} "
                        f"(first seen on line {seen_ids[prompt_id]})")
                seen_ids[prompt_id] = line_num

                label_fields = _parse_label_fields(data, line_num)
                prompts.append(PromptData(prompt_id, text, line_num, **label_fields))
                
            except json.JSONDecodeError as e:
                raise ValueError(f"Invalid JSON on line {line_num}: {e}")
    
    return prompts


def load_prompts(file_path: str, format: str = 'auto') -> Tuple[List[PromptData], str]:
    """
    Load prompts from file.
    
    Args:
        file_path: Path to the prompts file
        format: Format ('txt', 'jsonl', or 'auto')
    
    Returns:
        Tuple of (prompts_list, detected_format)
    """
    if not Path(file_path).exists():
        raise FileNotFoundError(f"Prompts file not found: {file_path}")
    
    # Auto-detect format if needed
    if format == 'auto':
        format = detect_format(file_path)
    
    # Load based on format
    if format == 'txt':
        prompts = load_txt_prompts(file_path)
    elif format == 'jsonl':
        prompts = load_jsonl_prompts(file_path)
    else:
        raise ValueError(f"Unsupported format: {format}")
    
    if not prompts:
        raise ValueError(f"No prompts found in {file_path}")
    
    return prompts, format
