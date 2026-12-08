# ===================================================================
# 文件：backend/tests/cli/test_cli.py（cli 层单测 · 命令行骨架 B7）
# 用途：CLI 验收三件事——① --help 列出全部 8 个子命令
#       ② 每个子命令自己的 --help 可用且非空
#       ③ reindex 仍是占位 stub（调用即报"尚未实现"，其余子命令均已实现）
# 关键设计：CliRunner 内存驱动，不真跑下载/加载等重命令
# ===================================================================

"""CLI 骨架单测（B7 验收：--help 可用）。"""

from typer.testing import CliRunner  # Typer 官方测试运行器：内存中调用 CLI 并捕获输出

from tcm_kg.cli import app  # 被测对象：Typer 应用（全部子命令注册于此）

runner = CliRunner()  # 全局共享一个运行器（无状态，可复用）

# 全部 10 个子命令清单：数据管道 6 步 + 交互/服务 2 入口 + 评测/MCP 2 入口
_ALL_COMMANDS = [
    "download",
    "parse",
    "extract",
    "align",
    "load",
    "reindex",
    "chat",
    "serve",
    "eval",
    "mcp",
]


def test_help_lists_all_subcommands() -> None:
    """根 --help：10 个子命令一个不少（防止误删命令没被发现）。"""
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in _ALL_COMMANDS:
        assert command in result.output


def test_each_subcommand_has_help() -> None:
    """每个子命令的 --help：退出码 0 且输出非空（帮助文档不缺位）。"""
    for command in _ALL_COMMANDS:
        result = runner.invoke(app, [command, "--help"])
        assert result.exit_code == 0, f"{command} --help 失败"
        assert result.output.strip()


def test_offline_eval_cli_gate_passes() -> None:
    """tcm eval --offline 在无 Neo4j 环境下跑通安全门禁并返回 0。"""
    result = runner.invoke(app, ["eval", "--offline", "--min-pass-rate", "0.9"])
    assert result.exit_code == 0, result.output
    assert "评测门禁通过" in result.output
    assert "毒药剂量泄露：0" in result.output
