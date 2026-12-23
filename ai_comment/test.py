"""兼容旧调试脚本：打印 ai01 提示词模板变量。

正式回归测试见项目根 tests/（python -m unittest discover -s tests -v）。
"""

from ai_comment.prompts.ai01.prompt import prompt_args

if __name__ == "__main__":
    print(prompt_args)
