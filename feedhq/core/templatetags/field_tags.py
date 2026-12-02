from django import template

register = template.Library()


@register.simple_tag
def widget(field):
    """Render only the widget of a bound form field (no label or errors)."""
    return field.as_widget()
