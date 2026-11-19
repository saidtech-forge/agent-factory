# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""User-defined runtime: an argv template from config.

[runtimes.mytool]
argv = ["mytool", "--cd", "{cwd}", "--prompt-file", "{prompt_file}", "--out", "{output_file}"]
argv_read_only = [...]          # optional per-capability templates; fall back to `argv`
argv_write = [...]
prompt = "file"                 # file | stdin | argument  (argument needs a {prompt} placeholder)
output = "stdout"               # stdout | file | json:<dotted.field>
usage = "json:usage"            # optional dotted field in the stdout JSON
version_argv = ["mytool", "--version"]

Placeholders: {prompt_file} {cwd} {model} {profile} {output_file} {prompt} {skills_file} (the selected skills as
markdown, written next to the prompt file outside the worktree; empty when no skill was selected). An argv element
made only of a placeholder whose value is empty (e.g. no model configured) is dropped together with the option right
before it when that option starts with '-'.
"""

from __future__ import annotations

import json
import re
import subprocess
from typing import Any

from agent_factory.runtimes.base import (
    CAPABILITIES,
    READ_ONLY,
    Adapter,
    Invocation,
    ProcessOutcome,
    RuntimeConfigError,
    read_text,
    resolve_binary,
)

PLACEHOLDER = re.compile(r"\{(prompt_file|cwd|model|profile|output_file|prompt|skills_file)\}")


def dotted(data: Any, path: str) -> Any:
    for key in [k for k in path.split(".") if k]:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def render(template: list[str], values: dict[str, str]) -> list[str]:
    out: list[str] = []
    for item in template:
        item = str(item)
        only = PLACEHOLDER.fullmatch(item)
        if only and not values.get(only.group(1)):
            if out and out[-1].startswith("-"):
                out.pop()
            continue
        out.append(PLACEHOLDER.sub(lambda m: values.get(m.group(1), ""), item))
    return out


class CommandRuntime(Adapter):
    def __init__(self, name: str, overrides: dict):
        super().__init__(overrides)
        self.name = name
        self.prompt_mode = str(overrides.get("prompt", "file"))
        self.output_mode = str(overrides.get("output", "stdout"))
        if self.prompt_mode not in {"file", "stdin", "argument"}:
            raise RuntimeConfigError(f"runtime {name}: prompt must be file, stdin or argument")
        if not (self.output_mode in {"stdout", "file"} or self.output_mode.startswith("json:")):
            raise RuntimeConfigError(f"runtime {name}: output must be stdout, file or json:<field>")
        for capability in ("read-only", "write"):
            if not self.template(capability):
                raise RuntimeConfigError(f"runtime {name}: no argv template for {capability}")

    def template(self, capability: str) -> list[str]:
        key = "argv_read_only" if capability == READ_ONLY else "argv_write"
        return list(self.overrides.get(key) or self.overrides.get("argv") or [])

    def wants_skills_file(self, capability: str) -> bool:
        return any("{skills_file}" in str(item) for item in self.template(capability))

    def executable(self, capability: str = READ_ONLY) -> str | None:
        """The binary of the template for `capability` (read-only and write templates may differ)."""
        return resolve_binary(self.template(capability)[0])

    def available(self) -> tuple[bool, str]:
        missing = list(dict.fromkeys(self.template(c)[0] for c in CAPABILITIES if not self.executable(c)))
        if missing:
            return False, f"{', '.join(missing)} not found"
        exe = self.executable()
        version_argv = self.overrides.get("version_argv")
        if not version_argv:
            # Best effort: many tools answer --version; one that does not is still available.
            try:
                proc = subprocess.run([exe, "--version"], capture_output=True, timeout=30, check=False)
            except (OSError, subprocess.TimeoutExpired):
                return True, exe
            lines = (proc.stdout + proc.stderr).decode("utf-8", errors="replace").strip().splitlines()
            return True, lines[0] if proc.returncode == 0 and lines else exe
        try:
            proc = subprocess.run([str(a) for a in version_argv], capture_output=True, timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, str(exc)
        text = (proc.stdout + proc.stderr).decode("utf-8", errors="replace").strip().splitlines()
        return proc.returncode == 0, text[0] if text else exe

    def invocation(self, exe, prompt, prompt_path, cwd, capability, model, profile, work) -> Invocation:
        output_path = prompt_path.with_name(prompt_path.name.replace(".prompt.md", ".out.md"))
        output_path.unlink(missing_ok=True)
        skills_path = prompt_path.with_name(prompt_path.name.replace(".prompt.md", ".skills.md"))
        skills_path.unlink(missing_ok=True)
        if self.skills_text:
            skills_path.write_text(self.skills_text, encoding="utf-8", newline="\n")
        values = {
            "skills_file": str(skills_path) if self.skills_text else "",
            "prompt_file": str(prompt_path),
            "cwd": str(cwd),
            "model": model or "",
            "profile": profile or "",
            "output_file": str(output_path),
            "prompt": prompt if self.prompt_mode == "argument" else "",
        }
        argv = render(self.template(capability), values)
        argv[0] = exe
        stdin_path = prompt_path if self.prompt_mode == "stdin" else None
        return Invocation(argv=argv, stdin_path=stdin_path, output_path=output_path)

    def default_capability_args(self, capability: str) -> list[str]:
        return []

    def parse(self, outcome: ProcessOutcome, inv: Invocation) -> tuple[int, str, dict | None]:
        data = None
        if self.output_mode.startswith("json:") or str(self.overrides.get("usage", "")).startswith("json:"):
            try:
                data = json.loads(outcome.stdout)
            except json.JSONDecodeError:
                data = None
        if self.output_mode == "file":
            final = read_text(inv.output_path) or ""
        elif self.output_mode.startswith("json:"):
            value = dotted(data, self.output_mode[5:])
            final = value if isinstance(value, str) else ""
        else:
            final = outcome.stdout
        usage_spec = str(self.overrides.get("usage", ""))
        usage = dotted(data, usage_spec[5:]) if usage_spec.startswith("json:") else None
        return outcome.exit_code, final, usage if isinstance(usage, dict) else None
