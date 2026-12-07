import argparse
import itertools
import json
import os
import re
import sys
from pathlib import Path
import clang

from clang.cindex import Index


clang.cindex.Config.set_library_file('C:/Program Files/LLVM/bin/libclang.dll')


NODE_IDS = itertools.count(1)
INCLUDE_RE = re.compile(
    r'^[ \t]*\#[ \t]*include[ \t]*(?:<([^>\r\n]+)>|"([^"\r\n]+)")',
    re.MULTILINE,
)

KIND_NAMES = {
    "CLASS_DECL": "CXXRecordDecl",
    "STRUCT_DECL": "CXXRecordDecl",
    "UNION_DECL": "CXXRecordDecl",
    "CXX_METHOD": "CXXMethodDecl",
    "CONSTRUCTOR": "CXXConstructorDecl",
    "DESTRUCTOR": "CXXDestructorDecl",
    "PARM_DECL": "ParmVarDecl",
    "NAMESPACE": "NamespaceDecl",
    "TEMPLATE_TYPE_PARAMETER": "TemplateTypeParmDecl",
}


def canonical_path(path: str) -> str:
    return os.path.normcase(str(Path(path).resolve()))


def extract_includes(source: Path) -> list[str]:
    text = source.read_text(encoding="utf-8", errors="ignore")
    return [
        header.strip()
        for angle, quoted in INCLUDE_RE.findall(text)
        for header in [angle or quoted]
        if header.strip()
    ]


def clang_kind(cursor) -> str:
    name = cursor.kind.name

    if name in KIND_NAMES:
        return KIND_NAMES[name]

    if name.startswith("CXX_"):
        return "CXX" + "".join(
            part.capitalize() for part in name[4:].split("_")
        )

    return "".join(part.capitalize() for part in name.split("_"))


def location_json(location) -> dict:
    result = {
        "offset": location.offset,
        "line": location.line,
        "col": location.column,
    }

    if location.file is not None:
        result["file"] = location.file.name

    return result


def range_json(cursor) -> dict:
    return {
        "begin": location_json(cursor.extent.start),
        "end": location_json(cursor.extent.end),
    }


def is_in_main_file(cursor, main_file: str) -> bool:
    location_file = cursor.location.file

    return (
        location_file is not None
        and canonical_path(location_file.name) == main_file
    )


def serialize_children(cursor, main_file: str) -> list[dict]:
    result = []

    for child in cursor.get_children():
        serialized = serialize_node(child, main_file)

        if isinstance(serialized, list):
            result.extend(serialized)
        elif serialized is not None:
            result.append(serialized)

    return result


def serialize_node(cursor, main_file: str):
    children = serialize_children(cursor, main_file)

    if not is_in_main_file(cursor, main_file):
        return children

    node = {
        "id": f"0x{next(NODE_IDS):x}",
        "kind": clang_kind(cursor),
        "loc": location_json(cursor.location),
        "range": range_json(cursor),
    }

    if cursor.spelling:
        node["name"] = cursor.spelling

    if cursor.displayname and cursor.displayname != cursor.spelling:
        node["displayName"] = cursor.displayname

    if cursor.type.spelling:
        node["type"] = {"qualType": cursor.type.spelling}

    if cursor.is_definition():
        node["isDefinition"] = True

    if children:
        node["inner"] = children

    return node


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Dump main-file AST nodes and include headers as Clang-style JSON."
    )
    parser.add_argument("source", help="C/C++ source file")
    parser.add_argument("-o", "--output", type=Path, help="Output JSON file")
    args, clang_args = parser.parse_known_args()

    if clang_args and clang_args[0] == "--":
        clang_args = clang_args[1:]

    source = Path(args.source).resolve()
    main_file = canonical_path(str(source))

    translation_unit = Index.create().parse(
        str(source),
        args=["-std=c++17", *clang_args],
    )

    for diagnostic in translation_unit.diagnostics:
        print(diagnostic, file=sys.stderr)

    children = serialize_children(translation_unit.cursor, main_file)

    document = {
        "id": f"0x{next(NODE_IDS):x}",
        "kind": "TranslationUnitDecl",
        "loc": {},
        "range": {},
        "includes": extract_includes(source),
        "inner": children,
    }

    output = json.dumps(document, ensure_ascii=False, indent=2) + "\n"

    if args.output:
        args.output.write_text(output, encoding="utf-8")
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdout.write(output)

    return 0



if __name__ == "__main__":

    with open("solution.json", encoding="utf-8") as f:
        dump_header = False
        if len(sys.argv) > 2:
            dump_header = True
        j = json.load(f)
        index =  int(sys.argv[1])
        if index >= len(j):
            raise SystemExit(1)
        obj = j[index]
        if dump_header and (not("header" in obj)):
            raise SystemExit(2)
        source = Path(obj["cpp"]).resolve()
        if dump_header:
            source = Path(obj["header"]).resolve()
        main_file = canonical_path(str(source))
        pargs = ["-std=c++17"]
        pargs = pargs + obj["includes"] + obj["defines"]
        print(str(source), file=sys.stderr)
        print(pargs)
        translation_unit = Index.create().parse(
            str(source),
            args=pargs
        )

        for diagnostic in translation_unit.diagnostics:
            print(diagnostic, file=sys.stderr)

        children = serialize_children(translation_unit.cursor, main_file)

        document = {
            "id": f"0x{next(NODE_IDS):x}",
            "kind": "TranslationUnitDecl",
            "loc": {},
            "range": {},
            "includes": extract_includes(source),
            "inner": children,
        }

        output = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
        p = Path("dump_data.json")
        if dump_header:
            p = Path("dump_header.json")
        p.write_text(output, encoding="utf-8")
        #sys.stdout.reconfigure(encoding="utf-8")
        #sys.stdout.write(output)
        raise SystemExit(0)
    #raise SystemExit(main())