"""Customer codes from a per-company counter (owner, 30 Nov 2026;
services.next_customer_code, models.CustomerCounter, migration 0032).

The old text-sorted Max()+1 put CU999 above CU1000 and stepped through every
later code -- 2,281 queries, 1.3 s per create on live. Now: one locked counter
row, a fixed handful of queries, no duplicates, no gaps."""

import threading
import time

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext

from apps.company.models import Company
from apps.rental.models import Customer, CustomerCounter, highest_code_number
from apps.rental.services import next_customer_code
from apps.rental.tests.conftest import make_customer


def add(world, code, n):
    return make_customer(world, customer_code=code, mobile_no=f"5{n:08d}")


def take(company):
    with transaction.atomic():
        return next_customer_code(company)


def test_numbers_not_text_decide_the_next_code(world):
    add(world, "CU999", 1)
    add(world, "CU1000", 2)

    assert take(world["company"]) == "CU1001"
    assert take(world["company"]) == "CU1002"


def test_a_company_without_codes_starts_at_cu001_and_counts_on(world):
    assert take(world["company"]) == "CU001"
    assert take(world["company"]) == "CU002"
    assert CustomerCounter.objects.get(company=world["company"]).last_number == 2


def test_other_shapes_of_code_are_ignored(world):
    for n, code in enumerate(["CU12", "LEGACY-9000", "CU12A", "cu99999"], 1):
        add(world, code, n)

    assert highest_code_number(Customer.objects.filter(company=world["company"])) == 12
    assert take(world["company"]) == "CU013"


def test_the_cost_does_not_grow_with_the_customer_count(world):
    Customer.objects.bulk_create([
        Customer(company=world["company"], customer_code=f"CU{n:03d}", first_name="Test",
                 mobile_country_code="+971", mobile_no=f"5{n:08d}", mobile_full=f"9715{n:08d}")
        for n in range(1, 1501)
    ])
    take(world["company"])                               # first use seeds the counter

    with CaptureQueriesContext(connection) as queries:
        code = take(world["company"])

    assert code == "CU1502"
    work = [q["sql"] for q in queries if "SAVEPOINT" not in q["sql"]]   # the test's own atomic aside
    assert len(work) == 3, work                         # lock the counter, check the code, update


def test_a_failed_create_gives_its_number_back(world):
    add(world, "CU041", 1)
    with pytest.raises(RuntimeError), transaction.atomic():
        assert next_customer_code(world["company"]) == "CU042"
        raise RuntimeError("the save failed")

    assert take(world["company"]) == "CU042"            # no gap


def test_it_refuses_to_run_outside_a_transaction(world):
    # Every caller saves the customer in the same transaction; outside one the
    # counter lock would be gone before the save.
    from unittest import mock

    with mock.patch.object(transaction.get_connection(), "in_atomic_block", False), \
            pytest.raises(RuntimeError, match="inside the customer's transaction"):
        next_customer_code(world["company"])


def test_the_backstop_skips_a_code_already_taken(world):
    add(world, "CU005", 1)
    take(world["company"])                               # CU006, counter = 6
    add(world, "CU007", 2)                               # made outside the counter

    assert take(world["company"]) == "CU008"


@pytest.mark.django_db(transaction=True)
def test_two_creates_at_the_same_moment_get_different_codes(world):
    company_id, codes, errors = world["company"].pk, [], []
    add(world, "CU100", 1)

    def create(n):
        try:
            company = Company.objects.get(pk=company_id)
            with transaction.atomic():
                code = next_customer_code(company)
                time.sleep(0.3)                          # hold the lock while the other one asks
                Customer.objects.create(company=company, customer_code=code, first_name=f"T{n}",
                                        mobile_country_code="+971", mobile_no=f"59{n:07d}")
            codes.append(code)
        except Exception as error:                       # noqa: BLE001 -- reported below
            errors.append(repr(error))
        finally:
            connection.close()

    threads = [threading.Thread(target=create, args=(n,)) for n in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert sorted(codes) == ["CU101", "CU102"]
