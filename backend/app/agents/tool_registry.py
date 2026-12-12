"""Pin the complete built-in tool catalogue at Run creation."""
import json

from ..conversation_store import diagnostic, digest
from ..db import connection


def pin(context):
    from .runtime import ToolSpec
    from . import tools
    from ..verification.agent import ReadEvidenceArgs, ReadArtifactArgs, VerifyCandidateArgs, VerifyCitationsArgs, REVIEW_OUTPUTS
    with connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='conversation_diagnostics'").fetchone():
            return
        saved = db.execute("SELECT payload_json FROM conversation_diagnostics WHERE run_id=? AND kind='run_tool_contract_snapshot' ORDER BY created_at,rowid LIMIT 1", (context.run_id,)).fetchone()
    if saved:
        contracts = json.loads(saved[0])
    else:
        registered = {value.name: value for value in vars(tools).values() if isinstance(value, ToolSpec)}
        contracts = [{"name": t.name, "version": t.version, "input_schema": t.args_schema.model_json_schema(), "output_schema": t.output_schema()} for t in registered.values()]
        for name, schema in (("read_review_evidence", ReadEvidenceArgs), ("read_review_artifact", ReadArtifactArgs),
                             ("verify_review_candidate", VerifyCandidateArgs), ("verify_review_citations", VerifyCitationsArgs)):
            contracts.append({"name": name, "version": "1", "input_schema": schema.model_json_schema(), "output_schema": REVIEW_OUTPUTS[name].model_json_schema()})
        diagnostic(context.run_id, "workflow", "run_tool_contract_snapshot", contracts)
    context.tool_contracts.update({c["name"]+":"+c["version"]: digest(c) for c in contracts})
