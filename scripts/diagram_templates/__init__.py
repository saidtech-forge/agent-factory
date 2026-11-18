# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""SVG templates for the factory diagrams. Each module exposes NAME, TITLE, SLOTS and render(ctx) -> str."""

from . import a_to_z, council_personas, overview

TEMPLATES = {module.NAME: module for module in (a_to_z, overview, council_personas)}
