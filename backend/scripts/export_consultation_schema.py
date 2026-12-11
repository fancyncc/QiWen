"""Export the actual versioned workflow contracts for field-by-field review."""
import argparse
import json
from pathlib import Path

from pydantic.json_schema import models_json_schema
from app.consultation import contracts
from app.verification.agent import ReadEvidenceArgs, ReadArtifactArgs, VerifyCandidateArgs, VerifyCitationsArgs


def render():
    models = sorted((value for value in vars(contracts).values()
                     if isinstance(value, type) and issubclass(value, contracts.Contract)
                     and value is not contracts.Contract and value.__module__ == contracts.__name__),
                    key=lambda value: value.__name__)
    tools = {"read_review_evidence": ReadEvidenceArgs, "read_review_artifact": ReadArtifactArgs,
             "verify_review_candidate": VerifyCandidateArgs, "verify_review_citations": VerifyCitationsArgs}
    models += list(tools.values())
    refs, schema = models_json_schema([(model, "validation") for model in models],
                                      title="QiWen sequential workflow v1")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["contracts"] = {model.__name__: refs[(model, "validation")] for model in models}
    schema["review_tools"] = {name: refs[(model, "validation")] for name, model in tools.items()}
    return json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    path = Path(__file__).resolve().parents[2] / "docs/unified_workflow_contracts.schema.json"
    content = render()
    if args.check:
        if not path.exists() or path.read_text(encoding="utf-8") != content:
            raise SystemExit("Workflow schema export is out of date")
    else:
        path.write_text(content, encoding="utf-8")
    print("Workflow schema export verified" if args.check else "Workflow schema exported")


if __name__ == "__main__":
    main()
