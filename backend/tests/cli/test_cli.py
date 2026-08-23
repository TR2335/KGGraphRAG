"""CLI 骨架单测（B7 验收：--help 可用）。"""

from typer.testing import CliRunner

from tcm_kg.cli import app

runner = CliRunner()

_ALL_COMMANDS = ["download", "parse", "extract", "align", "load", "reindex", "chat"]


def test_help_lists_all_subcommands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in _ALL_COMMANDS:
        assert command in result.output


def test_each_subcommand_has_help() -> None:
    for command in _ALL_COMMANDS:
        result = runner.invoke(app, [command, "--help"])
        assert result.exit_code == 0, f"{command} --help 失败"
        assert result.output.strip()  # 帮助文本非空


def test_stub_command_signals_not_implemented() -> None:
    """download/parse/extract/align 已实现（C1/C3/C4/C6），load 仍是占位 stub。"""
    result = runner.invoke(app, ["load"])
    assert result.exit_code == 1
    assert "尚未实现" in result.output
