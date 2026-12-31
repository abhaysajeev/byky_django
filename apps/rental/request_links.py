"""Requests list -> a request's page -> Back to the same list view.

The list puts its own tab, filters and page into each row's link; the detail
page turns them back into its Back link. Only the choices travel, never the
rows: the list is read again when it opens. A detail page opened from anywhere
else (an order's page, a notification) goes back to the tab its request is on,
with no filter (client, 31 Dec 2026).
"""

from urllib.parse import urlencode

from django.urls import reverse

# The list's own parameters: nothing else in the address is passed on.
LIST_PARAMS = ("tab", "q", "from", "to", "kind", "branch", "page")


def _query(params):
    return urlencode([(key, params[key]) for key in LIST_PARAMS if params.get(key)])


def with_list(url, params, tab, page):
    """A row's link, carrying the list as it is shown."""
    shown = {key: params.get(key) for key in LIST_PARAMS} | {"tab": tab, "page": page if page > 1 else ""}
    return f"{url}?{_query(shown)}"


def back_to_list(params, tab):
    """The detail page's Back link; `tab` is where its request is listed."""
    return f"{reverse('rental-request-list')}?{_query(params if params.get('tab') else {'tab': tab})}"
