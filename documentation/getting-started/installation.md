# Installation

> Install the Cambridge Battlecode CLI and run your first local match.

## Requirements

* **Python 3.12 or 3.13** (3.14 is not supported)
* **pip** (comes with Python)

## Install

```bash
pip install cambc
```

This gives you both the CLI tool and the compiled Rust game engine as a native Python module. No Docker, Rust toolchain, or Node.js required.

> The `cambc` package includes the full game engine compiled for your platform. Supported: macOS (Apple Silicon + Intel), Linux (x86_64 + ARM64), Windows (x86_64).

## Verify

```bash
cambc --version
```

## Set up your project

```bash
cambc starter
```

This scaffolds a project with a `cambc.toml` config, `bots/` and `maps/` directories, a `.gitignore`, and optionally a starter bot. See the [CLI reference](cli.md#cambc-starter) for details.

## What's included

| Component             | Description                                                                               |
| --------------------- | ----------------------------------------------------------------------------------------- |
| `cambc` CLI           | Run local matches, open the visualiser, submit bots, trigger test runs                    |
| `cambc` Python module | Game types (`Team`, `EntityType`, `Direction`, `Position`, etc.) for use in your bot code |
| `titan_runner`        | The compiled Rust game engine (embedded, runs locally with no time limits)                |
