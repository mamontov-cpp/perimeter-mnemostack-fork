import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path

from mnemostack.config import Config
from mnemostack.graph.factory import make_graph_store

CLASS_KINDS = {"CXXRecordDecl", "ClassTemplateDecl"}
FUNCTION_KINDS = {
    "FunctionDecl",
    "CXXMethodDecl",
    "CXXConstructorDecl",
    "CXXDestructorDecl",
    "ConversionDecl",
}
REFERENCE_KINDS = {"DeclRefExpr", "MemberRefExpr"}
BUILTIN_TYPES = {
    "auto",
    "bool",
    "char",
    "char16_t",
    "char32_t",
    "double",
    "float",
    "int",
    "long",
    "long double",
    "long long",
    "short",
    "signed",
    "size_t",
    "unsigned",
    "void",
    "wchar_t",
}
ALIASES = {
    "CALLS": ("CALLS", "INVOKES"),
    "USES": ("USES", "REFERENCES"),
    "CREATES": ("CREATES", "INSTANTIATES"),
    "EXTENDS": ("EXTENDS", "INHERITS_FROM"),
    "IMPLEMENTS_INTERFACE": ("IMPLEMENTS", "IMPLEMENTS_INTERFACE"),
    "PART_OF": ("PART_OF", "BELONGS_TO"),
}


@dataclass(frozen=True)
class Context:
    namespaces: tuple[str, ...] = ()
    class_name: str | None = None
    function_name: str | None = None
    write_refs: frozenset[str] = frozenset()
    read_write_refs: frozenset[str] = frozenset()


def qualified(parts: tuple[str, ...], name: str) -> str:
    return "::".join((*parts, name)) if parts else name


def children(node: dict) -> list[dict]:
    return node.get("inner", [])


def node_file(node: dict, default: str) -> str:
    return node.get("loc", {}).get("file") or default


def node_type(node: dict) -> str:
    return node.get("type", {}).get("qualType", "")


def normalize_type(raw: str) -> str:
    value = re.sub(r"\b(class|struct|union|enum|const|volatile|typename)\b", " ", raw)
    value = re.sub(r"[*&\[\]]", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def return_type(node: dict) -> str:
    return normalize_type(node_type(node).split("(", 1)[0])


def is_builtin_or_standard(raw: str) -> bool:
    value = normalize_type(raw)
    return not value or value in BUILTIN_TYPES or value.startswith("std::")


def walk(node: dict):
    yield node
    for child in children(node):
        yield from walk(child)


def document_file(document: dict) -> str:
    root_file = document.get("loc", {}).get("file")
    if root_file:
        return str(Path(root_file).resolve())
    for node in walk(document):
        file = node.get("loc", {}).get("file")
        if file:
            return str(Path(file).resolve())
    raise ValueError("AST document has no source file in any node location")


class Analyzer:
    def __init__(self, documents: list[dict]):
        self.documents = documents
        self.relationships = {}
        self.source_cache = {}
        self.classes_by_short_name = defaultdict(set)
        self.functions_by_short_name = defaultdict(set)
        self.function_classes = {}
        self.field_owners = defaultdict(set)

        for document in documents:
            file = document_file(document)
            for node in children(document):
                self._register(node, Context(), file)

    def source(self, file: str) -> bytes:
        if file not in self.source_cache:
            try:
                self.source_cache[file] = Path(file).read_bytes()
            except OSError:
                self.source_cache[file] = b""
        return self.source_cache[file]

    def source_range(self, node: dict, file: str) -> str:
        text = self.source(file)
        start = node.get("range", {}).get("begin", {}).get("offset")
        end = node.get("range", {}).get("end", {}).get("offset")
        if not isinstance(start, int) or not isinstance(end, int):
            return ""
        return text[start:end].decode("utf-8", errors="ignore")

    def source_owner(self, node: dict, file: str) -> str | None:
        text = self.source(file)
        start = node.get("range", {}).get("begin", {}).get("offset")
        location = node.get("loc", {}).get("offset")
        if not isinstance(start, int) or not isinstance(location, int):
            return None
        prefix = text[start:location].decode("utf-8", errors="ignore")
        match = re.search(r"([A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)::\s*$", prefix)
        return match.group(1) if match else None

    def class_for_method(self, node: dict, context: Context, file: str) -> str | None:
        if context.class_name:
            return context.class_name
        owner = self.source_owner(node, file)
        if not owner:
            return None
        if "::" in owner:
            return owner
        return qualified(context.namespaces, owner)

    def _register(self, node: dict, context: Context, file: str) -> None:
        kind = node.get("kind")
        name = node.get("name", "")
        file = node_file(node, file)

        if kind == "NamespaceDecl" and name:
            child_context = replace(context, namespaces=(*context.namespaces, name))
        elif kind in CLASS_KINDS and name:
            class_name = self._class_name(name, context)
            self.classes_by_short_name[name].add(class_name)
            child_context = replace(context, class_name=class_name)
        elif kind in FUNCTION_KINDS and name:
            class_name = self.class_for_method(node, context, file)
            parts = class_name.split("::") if class_name else list(context.namespaces)
            function_name = qualified(tuple(parts), name)
            self.functions_by_short_name[name].add(function_name)
            if class_name:
                self.function_classes[function_name] = class_name
                self.classes_by_short_name[class_name.split("::")[-1]].add(class_name)
            child_context = replace(context, class_name=class_name, function_name=function_name)
        else:
            child_context = context

        if kind == "TypeRef" and re.match(r"^(?:class|struct|union)\s+", name):
            class_name = normalize_type(name)
            if not is_builtin_or_standard(class_name):
                self.classes_by_short_name[class_name.split("::")[-1]].add(class_name)

        if kind == "FieldDecl" and name and context.class_name:
            self.field_owners[name].add(context.class_name)

        for child in children(node):
            self._register(child, child_context, file)

    def _class_name(self, name: str, context: Context) -> str:
        if context.class_name:
            return f"{context.class_name}::{name}"
        return qualified(context.namespaces, name)

    def resolve_class(self, raw: str, known_only: bool = False) -> str | None:
        value = normalize_type(raw)
        if is_builtin_or_standard(value):
            return None
        short_name = value.split("::")[-1]
        candidates = self.classes_by_short_name.get(short_name, set())
        if len(candidates) == 1:
            return next(iter(candidates))
        if value in candidates:
            return value
        return None if known_only else value

    def resolve_function(self, name: str) -> str:
        candidates = self.functions_by_short_name.get(name, set())
        if len(candidates) == 1:
            return next(iter(candidates))
        return name

    def call_target(self, call: dict) -> str | None:
        call_children = children(call)
        if not call_children:
            return None
        reference = next(
            (
                node
                for node in walk(call_children[0])
                if node.get("kind") in REFERENCE_KINDS and node.get("name")
            ),
            None,
        )
        if reference is None:
            return None

        name = call.get("name") or reference["name"]
        if reference.get("kind") == "MemberRefExpr" and name == reference.get("name"):
            for receiver in walk(reference):
                if receiver is reference:
                    continue
                owner = self.resolve_class(node_type(receiver), known_only=True)
                if owner:
                    target = f"{owner}::{name}"
                    self.function_classes[target] = owner
                    return target
        return self.resolve_function(name)

    def add(
        self,
        subject: str,
        subject_label: str,
        predicate: str,
        obj: str,
        obj_label: str,
        source: str,
        line: int | None = None,
    ) -> None:
        if not subject or not obj or subject == obj:
            return
        for relationship_type in ALIASES.get(predicate, (predicate,)):
            key = (subject, subject_label, relationship_type, obj, obj_label)
            self.relationships.setdefault(
                key,
                {
                    "subject": subject,
                    "subject_label": subject_label,
                    "predicate": relationship_type,
                    "obj": obj,
                    "obj_label": obj_label,
                    "properties": {
                        key: value
                        for key, value in {"source": source, "line": line}.items()
                        if value is not None
                    },
                },
            )

    def add_class_usage(self, class_name: str | None, raw_type: str, file: str) -> None:
        if not class_name:
            return
        target = self.resolve_class(raw_type, known_only=True)
        if target:
            self.add(class_name, "Class", "USES", target, "Class", file)

    def assignment_references(self, function: dict, file: str) -> tuple[frozenset, frozenset]:
        writes = set()
        reads_and_writes = set()
        for node in walk(function):
            kind = node.get("kind")
            if kind not in {"BinaryOperator", "CompoundAssignOperator"} or not children(node):
                continue
            compound = kind == "CompoundAssignOperator"
            if not compound:
                expression = self.source_range(node, file)
                if not re.search(r"(?<![=!<>+\-*/%&|^])=(?!=)", expression):
                    continue
            target_ids = {
                descendant.get("id")
                for descendant in walk(children(node)[0])
                if descendant.get("kind") in REFERENCE_KINDS and descendant.get("id")
            }
            (reads_and_writes if compound else writes).update(target_ids)
        return frozenset(writes), frozenset(reads_and_writes)

    def analyze(self) -> list[dict]:
        for document in self.documents:
            file = document_file(document)
            for include in document.get("includes", []):
                include_path = Path(include)
                candidate = Path(file).parent / include_path
                target = str(candidate.resolve()) if candidate.is_file() else include
                self.add(file, "File", "INCLUDES", target, "File", file)
            for node in children(document):
                self._analyze(node, Context(), file)
        return list(self.relationships.values())

    def _analyze(self, node: dict, context: Context, file: str) -> None:
        kind = node.get("kind")
        name = node.get("name", "")
        file = node_file(node, file)
        line = node.get("loc", {}).get("line")
        child_context = context

        if kind == "NamespaceDecl" and name:
            child_context = replace(context, namespaces=(*context.namespaces, name))

        elif kind in CLASS_KINDS and name:
            class_name = self._class_name(name, context)
            child_context = replace(context, class_name=class_name)
            if node.get("isDefinition"):
                self.add(class_name, "Class", "DEFINED_IN", file, "File", file, line)
            if context.namespaces:
                namespace = "::".join(context.namespaces)
                self.add(class_name, "Class", "PART_OF", namespace, "Namespace", file, line)
                self.add(namespace, "Namespace", "CONTAINS", class_name, "Class", file, line)
            for base in children(node):
                if base.get("kind") != "CXXBaseSpecifier":
                    continue
                base_name = self.resolve_class(node_type(base) or base.get("name", ""))
                if not base_name:
                    continue
                short_base = base_name.split("::")[-1]
                interface = re.match(r"I[A-Z]", short_base) or "interface" in short_base.lower()
                predicate = "IMPLEMENTS_INTERFACE" if interface else "EXTENDS"
                self.add(class_name, "Class", predicate, base_name, "Class", file, line)

        elif kind in FUNCTION_KINDS and name:
            class_name = self.class_for_method(node, context, file)
            parts = class_name.split("::") if class_name else list(context.namespaces)
            function_name = qualified(tuple(parts), name)
            writes, reads_and_writes = self.assignment_references(node, file)
            child_context = replace(
                context,
                class_name=class_name,
                function_name=function_name,
                write_refs=writes,
                read_write_refs=reads_and_writes,
            )
            if node.get("isDefinition"):
                self.add(function_name, "Function", "DEFINED_IN", file, "File", file, line)
                if class_name:
                    self.add(class_name, "Class", "IMPLEMENTED_IN", file, "File", file, line)
            if class_name:
                self.add(class_name, "Class", "HAS_METHOD", function_name, "Function", file, line)
                self.add_class_usage(class_name, return_type(node), file)

            parameters = [child for child in children(node) if child.get("kind") == "ParmVarDecl"]
            for parameter in parameters:
                if class_name:
                    self.add_class_usage(class_name, node_type(parameter), file)
                parameter_type = normalize_type(node_type(parameter))
                if self.is_stream_type(parameter_type):
                    self.add(
                        function_name,
                        "Function",
                        "CONSUMES",
                        parameter_type,
                        "Type",
                        file,
                        line,
                    )

            result_type = return_type(node)
            if self.is_stream_type(result_type):
                self.add(function_name, "Function", "PRODUCES", result_type, "Type", file, line)
            if parameters and result_type and result_type != "void":
                input_type = normalize_type(node_type(parameters[0]))
                if input_type and input_type != result_type:
                    self.add(
                        input_type,
                        "Type",
                        "TRANSFORMS",
                        function_name,
                        "Function",
                        file,
                        line,
                    )
                    self.add(
                        function_name,
                        "Function",
                        "TRANSFORMS",
                        result_type,
                        "Type",
                        file,
                        line,
                    )

        elif kind == "FieldDecl" and name and context.class_name:
            field_name = f"{context.class_name}::{name}"
            self.add(context.class_name, "Class", "HAS_FIELD", field_name, "Field", file, line)

        elif kind == "VarDecl" and context.class_name:
            self.add_class_usage(context.class_name, node_type(node), file)

        elif kind == "TypeRef" and name and context.class_name:
            self.add_class_usage(context.class_name, name, file)

        elif kind in REFERENCE_KINDS and name and context.function_name:
            owners = self.field_owners.get(name, set())
            if context.class_name in owners:
                owners = {context.class_name}
            for owner in owners:
                node_id = node.get("id")
                if node_id in context.write_refs or node_id in context.read_write_refs:
                    self.add(
                        context.function_name,
                        "Function",
                        "WRITES_FIELD",
                        owner,
                        "Class",
                        file,
                        line,
                    )
                if node_id not in context.write_refs:
                    self.add(
                        context.function_name,
                        "Function",
                        "READS_FIELD",
                        owner,
                        "Class",
                        file,
                        line,
                    )

        elif kind == "CallExpr" and context.function_name:
            callee_name = self.call_target(node)
            if callee_name:
                self.add(
                    context.function_name,
                    "Function",
                    "CALLS",
                    callee_name,
                    "Function",
                    file,
                    line,
                )
                callee_class = self.function_classes.get(callee_name)
                if context.class_name and callee_class:
                    self.add(
                        context.class_name,
                        "Class",
                        "CALLS",
                        callee_class,
                        "Class",
                        file,
                        line,
                    )

        elif kind == "CXXNewExpr":
            created = self.resolve_class(node_type(node))
            if not created:
                reference = next(
                    (child for child in walk(node) if child.get("kind") == "TypeRef"),
                    None,
                )
                created = self.resolve_class(reference.get("name", "")) if reference else None
            if created and context.class_name:
                self.add(context.class_name, "Class", "CREATES", created, "Class", file, line)
            elif created and context.function_name:
                self.add(context.function_name, "Function", "CREATES", created, "Class", file, line)

        elif kind == "CXXThrowExpr":
            thrown = next((node_type(child) for child in children(node) if node_type(child)), "")
            exception = self.resolve_class(thrown)
            if exception and context.class_name:
                self.add(context.class_name, "Class", "THROWS", exception, "Class", file, line)
            elif exception and context.function_name:
                self.add(context.function_name, "Function", "THROWS", exception, "Class", file, line)

        elif kind == "CXXCatchStmt":
            variable = next((child for child in children(node) if child.get("kind") == "VarDecl"), None)
            exception = self.resolve_class(node_type(variable)) if variable is not None else None
            if exception and context.class_name:
                self.add(context.class_name, "Class", "HANDLES", exception, "Class", file, line)
            elif exception and context.function_name:
                self.add(context.function_name, "Function", "HANDLES", exception, "Class", file, line)

        for child in children(node):
            self._analyze(child, child_context, file)

    @staticmethod
    def is_stream_type(value: str) -> bool:
        lowered = value.lower()
        return any(
            marker in lowered
            for marker in ("stream", "generator", "reader", "writer", "channel", "queue")
        )


def load_documents(paths: list[Path]) -> list[dict]:
    documents = []
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            documents.extend(data)
        else:
            documents.append(data)
    return documents


def main() -> int:
    cfg = Config.load()
    parser = argparse.ArgumentParser(
        description="Extract code relationships from astdump JSON and write them to Mnemostack's graph."
    )
    parser.add_argument("inputs", nargs="+", type=Path, help="AST JSON files produced by astdump.py")
    parser.add_argument("--memgraph-uri", default=cfg.graph.uri or "bolt://localhost:7687")
    parser.add_argument("--tenant", default=cfg.recall.tenant)
    parser.add_argument("--dry-run", action="store_true", help="Print relationships without writing")
    args = parser.parse_args()

    relationships = Analyzer(load_documents(args.inputs)).analyze()
    if args.dry_run:
        sys.stdout.reconfigure(encoding="utf-8")
        print(json.dumps(relationships, ensure_ascii=False, indent=2))
        return 0

    store = make_graph_store(
        args.memgraph_uri,
        timeout=cfg.graph.timeout,
        user=cfg.graph.user or "",
        password=cfg.graph.password or "",
        database=cfg.graph.database,
    )
    try:
        triples = []
        for relationship in relationships:
            triple = relationship.copy()
            if args.tenant:
                triple["tenant"] = args.tenant
            triples.append(triple)
        errors = store.add_triples(triples)
    finally:
        store.close()

    failed = 0
    for relationship, error in zip(relationships, errors, strict=False):
        if error is not None:
            failed += 1
            print(
                f"warning: {relationship['predicate']} {relationship['subject']} -> "
                f"{relationship['obj']}: {error}",
                file=sys.stderr,
            )

    counts = Counter(relationship["predicate"] for relationship in relationships)
    summary = ", ".join(f"{name}={count}" for name, count in sorted(counts.items()))
    print(f"Processed {len(relationships)} relationships ({failed} failed). {summary}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
