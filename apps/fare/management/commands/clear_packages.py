"""Clear every package -- and every order that used one -- so packages start fresh.

Owner, 7 Dec 2026: the package screen was reworked (time slabs like fare
rules, price checks), so the packages testers made on qa and dev are cleared,
together with the orders that applied them and everything hanging off those
orders (lines, events, invoices, credit notes, payments, requests, ...).
deploy/deploy.sh runs this once per copy, on qa and dev only, after its
database backup. Live had no packages.

What goes:
  - every package (its items, selectable items and time slabs with it);
  - every order with a line on a package -- the whole order, not one line;
  - every row that points at anything above, at any depth. A row whose
    relation is SET_NULL is kept and its pointer cleared instead.

One transaction: either all of it goes, or nothing does. --dry-run counts
what would go and changes nothing.
"""

from collections import defaultdict

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, models, transaction

from apps.fare.models import Package
from apps.rental.models import Order, OrderItem

KEEP = (models.SET_NULL, models.SET_DEFAULT)
REFUSE_ON_LIVE = "live"


def _reverse_relations(model):
    """Every relation another model (or this one) holds to `model`,
    related_name="+" and auto-created M2M tables included."""
    for field in model._meta.get_fields(include_hidden=True):
        if field.is_relation and field.auto_created and not field.concrete and (field.one_to_many or field.one_to_one):
            yield field


def plan(roots):
    """{model: set of pks to delete}, {(model, field name): set of pks to clear},
    from the root querysets outwards."""
    doomed = defaultdict(set)
    cleared = defaultdict(set)
    queue = []
    for qs in roots:
        new = set(qs.values_list("pk", flat=True)) - doomed[qs.model]
        if new:
            doomed[qs.model] |= new
            queue.append((qs.model, new))
    while queue:
        model, pks = queue.pop()
        for rel in _reverse_relations(model):
            child, field = rel.related_model, rel.field
            rows = set(child._base_manager.filter(**{f"{field.name}__in": pks}).values_list("pk", flat=True))
            if not rows:
                continue
            if rel.on_delete in KEEP:
                cleared[(child, field.name)] |= rows
                continue
            new = rows - doomed[child]
            if new:
                doomed[child] |= new
                queue.append((child, new))
    # A row that goes anyway needs no clearing.
    for (child, name), rows in list(cleared.items()):
        rows -= doomed.get(child, set())
        if not rows:
            del cleared[(child, name)]
    return {m: p for m, p in doomed.items() if p}, cleared


class Command(BaseCommand):
    help = "Delete every package and every order that used one, with everything hanging off them."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Count what would go; change nothing.")

    def handle(self, *args, dry_run=False, **options):
        import os

        copy = " ".join(os.environ.get(k, "") for k in ("DJANGO_COOKIE_PREFIX", "LOG_ENVIRONMENT")).lower()
        if REFUSE_ON_LIVE in copy:
            raise CommandError("Refused: this is the live copy.")

        on_packages = OrderItem.objects.filter(offer__isnull=False).values("order")
        with transaction.atomic():
            doomed, cleared = plan([Package.objects.all(), Order.objects.filter(pk__in=on_packages)])
            for model, pks in sorted(doomed.items(), key=lambda item: item[0]._meta.label):
                self.stdout.write(f"  delete {model._meta.label:<40} {len(pks):>7}")
            for (model, name), pks in sorted(cleared.items(), key=lambda item: item[0][0]._meta.label):
                self.stdout.write(f"  clear  {model._meta.label + '.' + name:<40} {len(pks):>7}")
            if not doomed:
                self.stdout.write("No packages and no package orders -- nothing to clear.")
                return
            if dry_run:
                self.stdout.write("Dry run -- nothing changed.")
                transaction.set_rollback(True)
                return
            for (model, name), pks in cleared.items():
                model._base_manager.filter(pk__in=pks).update(**{name: None})
            # Raw deletes in any order: the database checks its foreign keys
            # (deferred) once, at commit, when every row above is gone.
            for model, pks in doomed.items():
                model._base_manager.filter(pk__in=pks)._raw_delete(connection.alias)
        self.stdout.write(self.style.SUCCESS(
            f"Cleared {len(doomed.get(Package, ()))} package(s) and {len(doomed.get(Order, ()))} order(s)."))
