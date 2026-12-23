from ai_comment import prompts
from ai_comment.prompts.base_template import PromptObjectGen

my_prompt = PromptObjectGen(__file__)
prompts.prompt_registry.register(my_prompt)
