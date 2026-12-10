"""POST /api/v1/operator/customers/update-name (owner, 10 Dec 2026): any
signed-in operator renames a customer by customer_id. Only the customer record
changes; orders and invoices keep their saved name. Every change is logged
(CustomerNameChange), shown on no screen."""

from apps.rental.models import Customer, CustomerNameChange
from apps.rental.tests.conftest import make_customer
from apps.rental.tests.test_api import call, fresh_throttle, token, world  # noqa: F401 (fixtures)

URL = "/api/v1/operator/customers/update-name"


def rename(client, token, **request_data):  # noqa: F811
    return call(client, URL, request_data, token=token)


def test_a_customer_is_renamed_and_the_change_logged(client, world, token):  # noqa: F811
    customer = make_customer(world, first_name="Ahmed", last_name="Ali")

    body = rename(client, token, customer_id=customer.pk, first_name="  Ahmad ", last_name="Al Ali").json()

    assert body["code"] == "ok", body
    assert (body["data"]["first_name"], body["data"]["last_name"], body["data"]["changed"]) == (
        "Ahmad", "Al Ali", True)
    customer.refresh_from_db()
    assert (customer.first_name, customer.last_name) == ("Ahmad", "Al Ali")
    log = CustomerNameChange.objects.get()
    assert (log.old_first_name, log.old_last_name, log.new_first_name, log.new_last_name) == (
        "Ahmed", "Ali", "Ahmad", "Al Ali")
    assert log.created_by.username and log.branch == world["adc1"] and log.device_id is not None


def test_the_same_name_again_changes_and_logs_nothing(client, world, token):  # noqa: F811
    customer = make_customer(world, first_name="Ahmed", last_name="")

    body = rename(client, token, customer_id=customer.pk, first_name="Ahmed").json()

    assert body["code"] == "ok" and body["data"]["changed"] is False
    assert not CustomerNameChange.objects.exists()


def test_each_change_is_a_new_log_row(client, world, token):  # noqa: F811
    customer = make_customer(world, first_name="A")
    rename(client, token, customer_id=customer.pk, first_name="B")
    rename(client, token, customer_id=customer.pk, first_name="C", last_name="D")

    rows = list(CustomerNameChange.objects.order_by("at", "id").values_list("old_first_name", "new_first_name"))
    assert rows == [("A", "B"), ("B", "C")]


def test_first_name_is_required_and_lengths_match_create(client, world, token):  # noqa: F811
    customer = make_customer(world)

    missing = rename(client, token, customer_id=customer.pk)
    too_long = rename(client, token, customer_id=customer.pk, first_name="x" * 101)

    assert missing.status_code == 400 and "first_name" in missing.json()["data"]["errors"]
    assert too_long.status_code == 400 and "first_name" in too_long.json()["data"]["errors"]
    assert Customer.objects.get().first_name == "Ahmed" and not CustomerNameChange.objects.exists()


def test_an_unknown_or_other_company_customer_is_404(client, world, token):  # noqa: F811
    theirs = make_customer(world, company=world["other"], customer_code="CU009", mobile_no="509999999")

    assert rename(client, token, customer_id=999999, first_name="X").status_code == 404
    assert rename(client, token, customer_id=theirs.pk, first_name="X").status_code == 404
    theirs.refresh_from_db()
    assert theirs.first_name == "Ahmed"


def test_needs_a_signed_in_operator(client, world):  # noqa: F811
    assert rename(client, None, customer_id=1, first_name="X").status_code == 401
