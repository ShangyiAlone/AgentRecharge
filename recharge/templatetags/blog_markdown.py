from django import template
from django.utils.safestring import mark_safe
from markdown_it import MarkdownIt

register = template.Library()


@register.filter
def blog_markdown(value):
    # js-default disables raw HTML. The parser also rejects dangerous link
    # schemes; never enable raw HTML when rendering operator-authored posts.
    renderer = MarkdownIt('js-default', {'html': False, 'breaks': True})
    return mark_safe(renderer.render(str(value or '')))
