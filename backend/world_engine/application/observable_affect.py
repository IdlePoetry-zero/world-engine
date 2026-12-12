"""Do not expose arbitrary inner monologue as an observable expression."""

from __future__ import annotations

# Legacy saves and provider outputs use free-form strings for mood. Only
# recognized, atomic affect labels can be interpreted without guessing about
# intent. Custom visible behavior is expressible through scoped open_state_tags.
_PUBLIC_AFFECT = frozenset("""
平静 心情平和 轻松 松快 平和 放松 安静 安心 畅快 开心 愉快 高兴 兴奋 兴致勃勃 喜悦 欣慰 害羞
专注 认真 严肃 凝重 疲惫 疲倦 困倦 慌张 不安 有些紧张 紧张 局促 焦虑 烦躁 恼火 愤怒 生气
低落 沮丧 难过 伤心 悲伤 失望 郁闷 震惊 诧异 惊讶 茫然 困惑 疑惑 好奇 担忧 警惕 冷静 冷淡
calm relaxed peaceful relieved content happy sad focused cheerful anxious tired worried upset serious
shy nervous curious excited alert surprised confused angry exhausted disappointed amused quiet tense
穏やか 喜び 楽しい 悲しい 眠い 驚き 緊張 集中
""".split())


def observable_affect(value: object) -> str | None:
    """A whole label or no inference. Never truncate prose or guess its mood."""
    if isinstance(value, str) and value.strip().lower() in _PUBLIC_AFFECT:
        return value.strip()
    return None
