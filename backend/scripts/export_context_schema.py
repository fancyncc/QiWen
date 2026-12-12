"""Export actual entry, summary, knowledge and MCP contracts without runtime data."""
import argparse
import json
from pathlib import Path

from app import query_understanding as query, conversation_summary as summary
from app.evidence_planning import EvidenceRequirement, RetrievalProposal
from app.knowledge_ingestion.records import RecordInput
from app.agents import tools
from app.agents.runtime import ToolSpec
from app.verification.agent import (ReadEvidenceArgs, ReadArtifactArgs, VerifyCandidateArgs, VerifyCitationsArgs, REVIEW_OUTPUTS)


def render():
    models = [query.Understanding, query.QueryPlanProposal, summary.ChangeSet, summary.SemanticChecks,
              EvidenceRequirement, RetrievalProposal, RecordInput]
    catalog = {value.name: {"version": value.version, "input_schema": value.args_schema.model_json_schema(),
                           "output_schema": value.output_schema(), "read_only": value.read_only, "max_retries": value.max_retries}
               for value in vars(tools).values() if isinstance(value, ToolSpec)}
    for name, schema in (("read_review_evidence", ReadEvidenceArgs), ("read_review_artifact", ReadArtifactArgs),
                         ("verify_review_candidate", VerifyCandidateArgs), ("verify_review_citations", VerifyCitationsArgs)):
        catalog[name] = {"version": "1", "input_schema": schema.model_json_schema(), "output_schema": REVIEW_OUTPUTS[name].model_json_schema(), "read_only": True, "max_retries": 3}
    return json.dumps({"schema_version": 1, "contracts": {value.__name__: value.model_json_schema() for value in models},
                       "tools": catalog}, ensure_ascii=False, sort_keys=True, indent=2)+"\n"


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    target = Path(__file__).resolve().parents[2]/"docs/context_runtime_contracts.schema.json"
    content = render()
    if args.check:
        if not target.exists() or target.read_text(encoding="utf-8") != content:
            raise SystemExit("Context runtime schema is out of date")
    else:
        target.write_text(content, encoding="utf-8")
    print("Context runtime schema verified" if args.check else "Context runtime schema exported")


if __name__ == "__main__":
    main()
