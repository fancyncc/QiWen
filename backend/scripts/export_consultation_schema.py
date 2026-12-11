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
                                      title="QiWen sequential workflow v2")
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
    fields_path = path.with_name("workflow_fields.md")
    schema = json.loads(content)
    lines = ["# Workflow v2 完整字段索引", "",
        "由 `python -m scripts.export_consultation_schema` 从实际契约生成，`--check` 同时校验本文件。",
        "所有 `$ref` 指向同名契约；required 表示字段必须出现，允许 null 不等于可省略。未列 default 即无默认值。",
        "JSON 列保留字段的类型、枚举、默认值、数量、长度和数值限制；跨字段及存储绑定校验见 contracts.py 和实施方案。",
        "字段语义与流程职责见 [实施方案](unified_workflow_implementation_plan.md)，机器校验版见 [完整 Schema](unified_workflow_contracts.schema.json)。", ""]
    for name, definition in sorted(schema["$defs"].items()):
        if "properties" not in definition:
            continue
        lines += ["## " + name, "", "| 字段 | 必填 | 完整字段约束（JSON Schema） |", "| --- | --- | --- |"]
        for field, spec in definition["properties"].items():
            rendered = json.dumps({k: v for k, v in spec.items() if k != "title"}, ensure_ascii=False, separators=(",", ":"))
            lines.append(f"| `{field}` | {'是' if field in definition.get('required', []) else '否'} | `{rendered.replace('|', '&#124;').replace('`', '&#96;')}` |")
        lines.append("")
    fields = "\n".join(lines).rstrip() + "\n"
    if args.check:
        if (not path.exists() or path.read_text(encoding="utf-8") != content
                or not fields_path.exists() or fields_path.read_text(encoding="utf-8") != fields):
            raise SystemExit("Workflow schema export is out of date")
    else:
        path.write_text(content, encoding="utf-8")
        fields_path.write_text(fields, encoding="utf-8")
    print("Workflow schema export verified" if args.check else "Workflow schema exported")


if __name__ == "__main__":
    main()
