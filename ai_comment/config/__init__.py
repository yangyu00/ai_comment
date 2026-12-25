"""配置层：环境变量声明、平台公共默认值、.env 加载与业务线启用集合。

本包不导出公共 API 门面；调用方一律从具体模块导入（如
``from ai_comment.config.settings import Settings``），避免门面与实现两处改名同步。
"""
