from __future__ import annotations

import argparse
import json

from skillcore.environment import build_environment_report, dependency_hint


def _format_report(report: dict[str, object]) -> str:
    python_info = report["python"]
    lines = [
        "Python: %s (%s)" % (
            python_info["version"],
            "OK" if python_info["ok"] else "版本过低",
        ),
        "  executable: %s" % python_info["executable"],
        "  minimum: %s" % python_info["minimum"],
        "Dependencies:",
    ]
    for item in report["dependencies"]:
        version = item["version"] or "not installed"
        lines.append(
            "  %-10s %-14s %s"
            % (item["distribution"], version, "OK" if item["ok"] else "MISSING")
        )
    lines.append("")
    lines.append("Environment OK" if report["ok"] else "Environment incomplete")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="检查本 skill 的 Python 解释器和依赖。")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = parser.parse_args(argv)

    report = build_environment_report()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(_format_report(report))
        if not report["ok"]:
            print()
            print(dependency_hint())
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
