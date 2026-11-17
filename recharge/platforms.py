from .security import Problem

SUPPORTED_PLATFORMS = ('GPT', 'Claude')


def normalize_platform(value):
    if not isinstance(value, str):
        raise Problem('请选择 GPT 或 Claude。')
    aliases = {'gpt': 'GPT', 'chatgpt': 'GPT', 'openai': 'GPT', 'claude': 'Claude', 'anthropic': 'Claude'}
    platform = aliases.get(value.strip().lower())
    if not platform:
        raise Problem('目前仅支持 GPT 和 Claude 充值。')
    return platform
