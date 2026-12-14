"""Exercise the Excel handoff with synthetic workbooks and in-memory SQLite."""
import csv
from io import BytesIO, StringIO
import unittest
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from sqlmodel import Session, SQLModel, create_engine, select

from app.models import Company, Contact, ContactRoute, Suppression
from app.services.importer import _extract_routes, import_contacts
from app.services.no_go_companies import import_no_go_companies, parse_no_go_company_file


READY = ("company", "country", "company_type", "full_name", "position", "email",
         "linkedin", "whatsapp", "source", "status", "priority", "notes")
EXCLUDED = ("original_row", "company", "email", "reason", "full_name")


def workbook(ready=READY, excluded=EXCLUDED, first="ready_import", second="excluded_rows", empty=False):
    book = Workbook()
    book.active.title = first
    book.active.append(ready)
    if not empty:
        row = {"company": "Alpha", "full_name": "Ann", "email": "ann@handoff.example.org"}
        book.active.append([row.get(key) for key in ready])
    other = book.create_sheet(second)
    other.append(excluded)
    row = {"original_row": 7, "company": "Beta", "email": "ben@handoff.example.org",
           "reason": "unverified_or_inferred", "full_name": "Ben"}
    other.append([row.get(key) for key in excluded])
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def status_workbook(rows, title="ready_import", header=READY):
    book = Workbook()
    book.active.title = title
    book.active.append(header)
    for name, local, status in rows:
        row = {"company": "Pair", "full_name": name, "email": f"{local}@handoff.example.org", "status": status}
        book.active.append([row.get(key) for key in header])
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


class ContactImportTests(unittest.TestCase):
    def test_no_go_company_columns_take_priority_over_a_persons_name(self):
        firm = "Demo, 示例"
        for header in ("Company", "company name", "公司名称"):
            for order in ((0, 1), (1, 0)):
                rows = [[row[i] for i in order] for row in (("Name", header), ("Demo Person", firm))]
                text = StringIO(newline="")
                csv.writer(text).writerows(rows)
                book = Workbook()
                for row in rows:
                    book.active.append(row)
                data = BytesIO()
                book.save(data)
                for ext, payload in (("csv", text.getvalue().encode("utf-8-sig")), ("xlsx", data.getvalue())):
                    with self.subTest(header=header, order=order, ext=ext):
                        self.assertEqual(parse_no_go_company_file(payload, "fixture." + ext), [firm])

    def test_no_go_retains_name_and_headerless_fallbacks(self):
        for text in ("Name\nDemo", "ID,Name\n1,Demo", "Demo,Company note"):
            with self.subTest(text=text):
                self.assertEqual(parse_no_go_company_file(text.encode(), "fixture.csv"), ["Demo"])

    def test_no_go_reports_unreadable_excel_without_returning_a_partial_list(self):
        data = workbook()
        invalid = [b"", data[:-40]]
        for broken_member in (None, "xl/workbook.xml", "xl/worksheets/sheet2.xml"):
            output = BytesIO()
            with ZipFile(BytesIO(data)) as src, ZipFile(output, "w") as dst:
                if broken_member:
                    for name in src.namelist():
                        payload = src.read(name)
                        dst.writestr(name, payload[:-5] if name == broken_member else payload)
            invalid.append(output.getvalue())
        empty = BytesIO()
        Workbook().save(empty)
        for filename in ("fixture.xlsx", "fixture.xlsm"):
            for case, payload in enumerate(invalid):
                with self.subTest(filename=filename, case=case):
                    with self.assertRaisesRegex(ValueError, "无法读取.*Excel"):
                        parse_no_go_company_file(payload, filename)
            self.assertEqual(parse_no_go_company_file(empty.getvalue(), filename), [])

    def test_no_go_rejects_ambiguous_names_before_writing_any_company(self):
        for statuses in (("new", "new"), ("new", "paused"), ("paused", "new")):
            with self.subTest(statuses=statuses):
                session = self.new_session()
                session.add_all([
                    Company(name="South", domain="south.example.org"),
                    Company(name="North Tools", domain="one.example.org", status=statuses[0]),
                    Company(name="NORTH   TOOLS", domain="two.example.org", status=statuses[1]),
                ])
                session.commit()
                names = ["South", "New Company", "North Tools"]
                with self.assertRaisesRegex(ValueError, "未写入.*第 3 项.*North Tools"):
                    import_no_go_companies(session, names, "fixture.csv")
                session.commit()
                self.assertEqual({c.domain: c.status for c in session.exec(select(Company))}, {
                    "south.example.org": "new", "one.example.org": statuses[0], "two.example.org": statuses[1],
                })

    def test_no_go_accepts_already_protected_names_without_rewriting_them(self):
        session = self.new_session()
        session.add_all([
            Company(name="North Tools", status="paused"),
            Company(name="NORTH TOOLS", is_blacklisted=True),
            Company(name="South"),
            Company(name="Unlisted"), Company(name="UNLISTED"),
        ])
        session.commit()
        names = ["North Tools", "NORTH  TOOLS", "South", "New Company"]
        result = import_no_go_companies(session, names, "fixture.csv")
        self.assertEqual(result, {"input": 4, "duplicates": 1, "created": 1, "updated": 1, "already_no_go": 1})
        self.assertEqual({c.name: (c.status, c.is_blacklisted) for c in session.exec(select(Company))}, {
            "North Tools": ("paused", False), "NORTH TOOLS": ("new", True),
            "South": ("blacklisted", False), "New Company": ("blacklisted", False),
            "Unlisted": ("new", False), "UNLISTED": ("new", False),
        })

    def new_session(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        SQLModel.metadata.create_all(engine)
        session = Session(engine)
        self.addCleanup(session.close)
        return session

    def test_excel_import_keeps_manual_company_notes_and_appends_new_details_once(self):
        session = self.new_session()
        original = "KEEP-321\n  手写备注"
        company = Company(name="Pair", customer_library="terminal", source="CRM manual entry", notes=original)
        session.add(company)
        session.commit()
        import_contacts(session, status_workbook([("Ann", "ann", "new")]), "contacts.xlsx")
        self.assertEqual(company.notes, original)
        book = Workbook()
        book.active.append(["company", "full_name", "email", "notes", "priority"])
        for i, detail in enumerate(("Longer detail", "Longer detail", "Long", "Longer detail")):
            book.active.append(["Pair", f"Name {i}", f"person{i}@handoff.example.org", detail, "B"])
        buffer = BytesIO()
        book.save(buffer)
        import_contacts(session, buffer.getvalue(), "contacts.xlsx")
        self.assertTrue(company.notes.startswith(original + "\n\n"))
        self.assertEqual(company.notes.splitlines().count("备注: Longer detail"), 1)
        self.assertEqual(company.notes.splitlines().count("备注: Long"), 1)
        before = (company.notes, company.updated_at)
        replay = import_contacts(session, buffer.getvalue(), "contacts.xlsx")
        self.assertEqual(replay["updated_companies"], 0)
        self.assertEqual((company.notes, company.updated_at), before)

    def test_replayed_source_rows_do_not_refresh_an_unchanged_company(self):
        session = self.new_session()
        data = status_workbook([(f"Name {i}", f"person{i}", "new") for i in range(12)])
        import_contacts(session, data, "contacts.xlsx")
        company = session.exec(select(Company)).one()
        before = (company.notes, company.updated_at)
        report = import_contacts(session, data, "contacts.xlsx")
        self.assertEqual(report["updated_companies"], 0)
        self.assertIn("原始位置: ready_import!2", company.notes)
        self.assertEqual((company.notes, company.updated_at), before)

    def test_uncached_status_formula_requires_recalculation_before_import(self):
        book = Workbook()
        book.active.title = "Other"
        sheet = book.create_sheet("ready_import")
        sheet.append(READY)
        for i, status in enumerate((None, '=IF(A3="Pair","unsubscribed","")')):
            data = {"company": "Pair", "full_name": f"Name {i}",
                    "email": f"person{i}@handoff.example.org", "status": status}
            sheet.append([data.get(key) for key in READY])
        buffer = BytesIO()
        book.save(buffer)
        session = self.new_session()
        with self.assertRaisesRegex(ValueError, "ready_import!J3"):
            import_contacts(session, buffer.getvalue(), "contacts.xlsx")
        self.assertFalse(session.exec(select(Contact)).all())
        self.assertFalse(session.exec(select(Company)).all())
        sheet["J3"] = "unsubscribed"
        sheet["L2"] = '=IF(1=1,"Note","")'
        buffer = BytesIO()
        book.save(buffer)
        report = import_contacts(session, buffer.getvalue(), "contacts.xlsx")
        self.assertEqual(report["created_contacts"], 1)
        self.assertEqual(session.exec(select(Contact.email)).one(), "person0@handoff.example.org")

    def test_uncached_status_checks_only_recipient_rows_including_merged_status(self):
        for merged in (False, True):
            book = Workbook()
            sheet = book.active
            sheet.title = "ready_import"
            sheet.append(READY)
            for i, (email, status) in enumerate((
                (None if merged else "no mailbox", '="unsubscribed"'),
                ("second@handoff.example.org", None),
                ("control@handoff.example.org", "new"),
            )):
                data = {"company": "Pair", "full_name": f"Name {i}", "email": email, "status": status}
                sheet.append([data.get(key) for key in READY])
            if merged:
                sheet.merge_cells("J2:J3")
            buffer = BytesIO()
            book.save(buffer)
            session = self.new_session()
            if merged:
                with self.assertRaisesRegex(ValueError, "ready_import!J2"):
                    import_contacts(session, buffer.getvalue(), "contacts.xlsx")
                self.assertFalse(session.exec(select(Contact)).all())
            else:
                report = import_contacts(session, buffer.getvalue(), "contacts.xlsx")
                self.assertEqual(report["created_contacts"], 2)

    def test_import_preserves_complete_mailboxes(self):
        session = self.new_session()
        local_parts = ("céline", "o'connor", "anne%group", "中文", "a/b", "o’neil", "a&copy")
        payload = status_workbook([(f"Pat {i}", local, "new") for i, local in enumerate(local_parts)])
        report = import_contacts(session, payload, "mailboxes.xlsx")
        self.assertEqual([session.get(Contact, i).email for i in report["contact_ids"]],
                         [local + "@handoff.example.org" for local in local_parts])

    def test_mixed_routes_keep_order_and_never_rescue_an_invalid_substring(self):
        domain = "@handoff.example.org"
        raw = (f"邮箱：<Ce\u0301line{domain}>；'O'Connor{domain}'、mail:anne%group{domain}，"
               f"céline{domain}/a/b{domain}|ana+sales{domain}/123456789\n"
               f'bad@@other{domain}, broken\\suffix{domain}, typo{domain}1, bad"alice{domain}')
        routes = _extract_routes(raw)
        self.assertEqual(routes["email"], [
            "céline" + domain, "o'connor" + domain, "anne%group" + domain,
            "a/b" + domain, "ana+sales" + domain,
        ])
        self.assertEqual(routes["phone"], ["123456789"])

    def test_only_complete_email_entities_are_decoded(self):
        routes = _extract_routes("o&#39;connor@x.org; anne&#x25;group@x.org; c&eacute;line@x.org; a&copy@x.org")
        self.assertEqual(routes["email"], ["o'connor@x.org", "anne%group@x.org", "céline@x.org", "a&copy@x.org"])

    def test_mailto_only_imports_explicit_recipients(self):
        session = self.new_session()
        book = Workbook()
        book.active.append(["company", "full_name", "email"])
        book.active.append(["A", "Ann", "mailto:?cc=hidden@x.org,other@x.org"])
        book.active.append(["B", "Pat", "MailTo:pat@x.org,jan@x.org?body=mailto:hidden@x.org"])
        buffer = BytesIO()
        book.save(buffer)
        report = import_contacts(session, buffer.getvalue(), "links.xlsx")
        self.assertEqual([session.get(Contact, i).email for i in report["contact_ids"]], ["pat@x.org"])
        self.assertEqual(set(session.exec(select(ContactRoute.route_value)).all()), {"pat@x.org", "jan@x.org"})

    def test_mailto_parameters_and_quoted_lists(self):
        for query in ("cc=b@x.org, c@x.org", "bcc=b@x.org; c@x.org", "subject=Hello&cc=b@x.org；c@x.org",
                      "body=Please; contact hidden@x.org", "body=Email:b@x.org",
                      "body=https://site.example.org/path,b@x.org"):
            with self.subTest(query=query):
                self.assertEqual(_extract_routes(f"mailto:a@x.org?{query}")["email"], ["a@x.org"])
        for value in ('"a@x.org,b@x.org"', "'a@x.org'|'b@x.org'", '"a@x.org"/"b@x.org"',
                      "mailto:a@x.org, b@x.org?cc=one@x.org,two@x.org"):
            with self.subTest(value=value):
                self.assertEqual(_extract_routes(value + "\nops?q@x.org")["email"],
                                 ["a@x.org", "b@x.org", "ops?q@x.org"])

    def test_only_mailto_recipients_are_percent_decoded_once(self):
        raw = ("Demo Person <MailTo:o%27connor@x.org,research%26team@x.org?cc=ignored@x.org>\n"
               "mailto:C%C3%A9line%2Bshop@x.org; mailto:pat+sales@x.org; "
               "mailto:ops%2526group@x.org; research%26team@x.org")
        self.assertEqual(_extract_routes(raw)["email"], [
            "o'connor@x.org", "research&team@x.org", "céline+shop@x.org",
            "pat+sales@x.org", "ops%26group@x.org", "research%26team@x.org",
        ])
        nested = "https://example.org/?next=mailto:research%26team@x.org?subject=Demo"
        self.assertEqual(_extract_routes(nested)["email"], [])

    def test_encoded_delimiters_cannot_split_a_mailto_recipient(self):
        for value in ("first%2Cother@x.org", "first@x.org%2Cother@x.org",
                      "first@x.org%0D%0ABcc%3Aother@x.org", "first%0Aother@x.org",
                      "first%FF@x.org"):
            with self.subTest(value=value):
                raw = f"mailto:{value}?subject=Demo&cc=hidden@x.org\nkept@x.org"
                self.assertEqual(_extract_routes(raw)["email"], ["kept@x.org"])
        for suffix in ("Bcc:other@x.org", "Cc: other@x.org"):
            self.assertEqual(_extract_routes(f"mailto:first@x.org%0D%0A{suffix}")["email"], [])
        self.assertEqual(_extract_routes("mailto:ok@x.org?body=Hello%0Aother@x.org")["email"], ["ok@x.org"])

    def test_mailto_and_literal_address_share_converter_protection(self):
        rows = [("Pat", "mailto:o%27connor", "new"), ("Pat", "o'connor", "unsubscribed"),
                ("Alex", "research&team", "new"), ("Alex", "mailto:research%26team", "paused"),
                ("Kim", "research%26team", "new")]
        session = self.new_session()
        report = import_contacts(session, status_workbook(rows), "fixture.xlsx")
        self.assertEqual(report["skipped"], {"protected_status": 2, "protected_email_conflict": 2})
        self.assertEqual(session.exec(select(Contact.email)).all(), ["research%26team@handoff.example.org"])

    def test_converter_exclusions_never_become_candidates(self):
        for header in (EXCLUDED, EXCLUDED[:-1]):
            with self.subTest(header=header):
                session = self.new_session()
                report = import_contacts(session, workbook(excluded=header), "renamed.xlsx")
                self.assertEqual((report["valid_sheets"], report["skipped_sheets"]), (1, 1))
                contacts = session.exec(select(Contact)).all()
                self.assertEqual([c.email for c in contacts], ["ann@handoff.example.org"])
                self.assertEqual(report["contact_ids"], [contacts[0].id])

    def test_converter_auxiliary_routes_cannot_reintroduce_excluded_mailboxes(self):
        book = load_workbook(BytesIO(workbook()))
        sheet = book["ready_import"]
        profile = "https://www.linkedin.com/in/synthetic-fixture"
        phone = "+1 202 555 0106"
        sheet["G2"] = f"{profile}\nmailto:info@handoff.example.org"
        sheet["H2"] = f"WhatsApp {phone}\nben@handoff.example.org"
        sheet.append(["Alpha", "", "", "Other", "", "", "", "office@handoff.example.org"])
        data = BytesIO()
        book.save(data)
        session = self.new_session()
        for _ in range(2):
            report = import_contacts(session, data.getvalue(), "contacts.xlsx")
            contacts = session.exec(select(Contact)).all()
            self.assertEqual([c.email for c in contacts], ["ann@handoff.example.org"])
            self.assertEqual(report["contact_ids"], [contacts[0].id])
            routes = session.exec(select(ContactRoute)).all()
            self.assertEqual({(r.route_type, r.route_value) for r in routes}, {
                ("email", "ann@handoff.example.org"), ("whatsapp", phone), ("linkedin", profile),
            })

    def test_ordinary_mixed_channels_still_supply_mailboxes(self):
        for title, headers in (("Contacts", READY), ("ready_import", READY + ("custom",))):
            with self.subTest(title=title):
                book = Workbook()
                book.active.title = title
                book.active.append(headers)
                book.active.append(["Alpha", "", "", "Ann", "", "", "", "ann@handoff.example.org"])
                data = BytesIO()
                book.save(data)
                session = self.new_session()
                import_contacts(session, data.getvalue(), "contacts.xlsx")
                self.assertEqual(session.exec(select(Contact.email)).all(), ["ann@handoff.example.org"])

    def test_converter_ignores_only_truly_empty_trailing_columns(self):
        for title in ("ready_import", "excluded_rows"):
            for extra in ("format", "merged_header", "new_header", "value"):
                with self.subTest(title=title, extra=extra):
                    book = load_workbook(BytesIO(workbook()))
                    blocked = {"company": "Delta", "email": "hold@handoff.example.org", "status": "paused"}
                    book["ready_import"].append([blocked.get(key) for key in READY])
                    sheet = book[title]
                    col = sheet.max_column + 1
                    if extra == "format":
                        sheet.cell(2, col).number_format = "@"
                    elif extra == "merged_header":
                        sheet.merge_cells(start_row=1, start_column=col - 1, end_row=1, end_column=col)
                    elif extra == "new_header":
                        sheet.cell(1, col).value = "Custom"
                    else:
                        sheet.cell(2, col).value = 0
                    data = BytesIO()
                    book.save(data)
                    session = self.new_session()
                    report = import_contacts(session, data.getvalue(), "edited.xlsx")
                    if extra in ("format", "merged_header"):
                        self.assertEqual(report["valid_sheets"], 1)
                        self.assertEqual(report["skipped"], {"protected_status": 1})
                        self.assertEqual(session.exec(select(Contact.email)).all(), ["ann@handoff.example.org"])
                    else:
                        self.assertEqual(report["valid_sheets"], 2)

    def test_empty_spacer_columns_keep_real_email_and_status_positions(self):
        for excluded in (EXCLUDED, EXCLUDED[:-1]):
            book = load_workbook(BytesIO(workbook(excluded=excluded)))
            ready = book["ready_import"]
            ready.append(["South", "FR", "", "Ann", "", "hold@handoff.example.org", "", "", "", "paused"])
            ready.append(["North", "UK", "", "Ann", "", "north@handoff.example.org", "", "", "", "new"])
            ready.insert_cols(1)
            ready.insert_cols(7)
            book["excluded_rows"].insert_cols(3)
            data = BytesIO()
            book.save(data)
            session = self.new_session()
            report = import_contacts(session, data.getvalue(), "spaced.xlsx")
            self.assertEqual((report["valid_sheets"], report["skipped"]), (1, {"protected_status": 1}))
            self.assertEqual(set(session.exec(select(Contact.email))), {
                "ann@handoff.example.org", "north@handoff.example.org"})
            self.assertEqual(set(session.exec(select(Company.name))), {"Alpha", "North"})

            ready["L3"] = '="unsubscribed"'
            data = BytesIO()
            book.save(data)
            with self.assertRaisesRegex(ValueError, "ready_import!L3"):
                import_contacts(self.new_session(), data.getvalue(), "formula.xlsx")
            book.close()

    def test_spacer_with_a_heading_or_data_is_an_ordinary_column(self):
        for title in ("ready_import", "excluded_rows"):
            for row, value in ((1, "Custom"), (2, 0), (2, "data")):
                book = load_workbook(BytesIO(workbook()))
                sheet = book[title]
                sheet.insert_cols(3)
                sheet.cell(row, 3).value = value
                data = BytesIO()
                book.save(data)
                book.close()
                report = import_contacts(self.new_session(), data.getvalue(), "extra.xlsx")
                self.assertEqual(report["valid_sheets"], 2)

    def test_empty_ready_sheet_does_not_fall_back_to_exclusions(self):
        session = self.new_session()
        with self.assertRaisesRegex(ValueError, "No importable email addresses.*No contacts were saved"):
            import_contacts(session, workbook(empty=True), "empty.xlsx")
        self.assertEqual(session.exec(select(Contact)).all(), [])

    def test_converter_filters_protected_rows_before_name_matching(self):
        session = self.new_session()
        blocked = [" UnSuBsCrIbEd ", "paused", "suppressed", "blacklisted", "left_company", "hard_bounce"]
        rows = [("Sam", f"old{i}", status) for i, status in enumerate(blocked)]
        rows.extend([("Sam", "sam", "new"), ("Ann", "ann", ""), ("Ben", "ben", "active"), ("Jo", "jo", "prospect")])
        payload = status_workbook(rows)
        expected = {f"{name}@handoff.example.org" for name in ("sam", "ann", "ben", "jo")}
        for _ in range(2):
            report = import_contacts(session, payload, "contacts.xlsx")
            self.assertEqual(report["skipped"], {"protected_status": len(blocked)})
            self.assertEqual({session.get(Contact, i).email for i in report["contact_ids"]}, expected)
            self.assertEqual(set(session.exec(select(ContactRoute.route_value)).all()), expected)
            self.assertEqual(session.exec(select(Company.status)).all(), ["new"])
            self.assertEqual(session.exec(select(Suppression)).all(), [])

    def test_protected_first_row_still_starts_a_new_company_group(self):
        for merged in (False, True):
            book = Workbook()
            sheet = book.active
            sheet.title = "ready_import"
            sheet.append(READY)
            sheet.append(["North", "Canada", "", "Same", "", "north@handoff.example.org", "", "", "", "new"])
            sheet.append(["South", "France", "", "Hidden", "Director", "hold@handoff.example.org",
                          "", "", "Private source", "paused", "A", "Private note"])
            sheet.append(["", "", "", "Same", "", "south@handoff.example.org"])
            sheet.append(["", "", "", "", "", "next@handoff.example.org"])
            if merged:
                sheet.merge_cells("A3:A5")
                sheet.merge_cells("B3:B5")
            data = BytesIO()
            book.save(data)
            for blocked in (False, True):
                with self.subTest(merged=merged, blocked=blocked):
                    session = self.new_session()
                    if blocked:
                        session.add(Company(name="South", status="blacklisted"))
                        session.commit()
                    report = import_contacts(session, data.getvalue(), "groups.xlsx")
                    expected = {"protected_status": 1}
                    if blocked:
                        expected["blacklisted_company"] = 2
                    self.assertEqual(report["skipped"], expected)
                    contacts = [session.get(Contact, key) for key in report["contact_ids"]]
                    self.assertEqual(len(contacts), 1 if blocked else 3)
                    self.assertEqual(set(session.exec(select(ContactRoute.route_value)).all()), {c.email for c in contacts})
                    if not blocked:
                        south = session.get(Company, contacts[1].company_id)
                        self.assertEqual((south.name, south.country), ("South", "France" if merged else None))
                        self.assertNotIn("Private", south.notes)
                        self.assertEqual((contacts[1].full_name, contacts[2].full_name), ("Same", "Team"))
                        self.assertEqual(contacts[2].company_id, south.id)
                        self.assertIsNone(contacts[2].position)

    def test_ordinary_status_column_is_not_a_converter_instruction(self):
        for options in ({"title": "Customers"}, {"header": ("company", "full_name", "email", "status")}):
            with self.subTest(options=options):
                payload = status_workbook([("Ann", "ann", "paused")], **options)
                report = import_contacts(self.new_session(), payload, "ordinary.xlsx")
                self.assertEqual(report["created_contacts"], 1)

    def test_new_company_primary_selection_checks_existence_without_loading_contacts(self):
        from sqlalchemy import event

        for existing in (False, True):
            with self.subTest(existing=existing):
                session = self.new_session()
                if existing:
                    session.add(Company(id="A", name="Pair"))
                    session.add(Contact(company_id="A", full_name="Pat", email="pat@handoff.example.org", status="paused"))
                    session.commit()
                    session.expunge_all()
                loaded = []

                @event.listens_for(session, "loaded_as_persistent")
                def track_load(_session, item):
                    if isinstance(item, Contact):
                        loaded.append(item.email)

                rows = [("Sam", "sam", "new"), ("Ann", "ann", "new")]
                report = import_contacts(session, status_workbook(rows), "new.xlsx")
                self.assertNotIn("pat@handoff.example.org", loaded)
                self.assertEqual([session.get(Contact, key).is_primary for key in report["contact_ids"]],
                                 [not existing, False])

    def test_email_identity_follows_validation_for_distinct_names_and_idn_aliases(self):
        session = self.new_session()
        historical = "a@xn--fa-hia.handoff.example.org"
        session.add_all([
            Company(id="A", name="Pair"),
            Contact(id=1, company_id="A", full_name="Earlier", email=historical, status="unsubscribed"),
            ContactRoute(contact_id=1, route_type="email", route_value=historical, is_primary=True, status="suppressed"),
        ])
        session.commit()
        book = Workbook()
        book.active.append(["company", "full_name", "email"])
        book.active.append(["Pair", "First", "Straẞe@handoff.example.org"])
        book.active.append(["Pair", "Second", "strasse@handoff.example.org"])
        book.active.append(["Pair", "Third", "a@faß.handoff.example.org"])
        book.active.append(["Pair", "Fourth", "a@fass.handoff.example.org"])
        payload = BytesIO()
        book.save(payload)
        for _ in range(2):
            report = import_contacts(session, payload.getvalue(), "addresses.xlsx")
            self.assertEqual([session.get(Contact, i).email for i in report["contact_ids"]], [
                "straße@handoff.example.org", "strasse@handoff.example.org", historical, "a@fass.handoff.example.org",
            ])
            self.assertEqual(session.get(Contact, 1).status, "unsubscribed")
            old = session.exec(select(ContactRoute).where(ContactRoute.contact_id == 1)).one()
            self.assertEqual((old.route_value, old.status), (historical, "suppressed"))

    def test_import_does_not_commit_a_savepoint_before_the_session_commit(self):
        from sqlalchemy import event

        session = self.new_session()
        session.exec(select(Company)).all()  # A logical session may not have begun a SQLite transaction.

        @event.listens_for(session, "before_commit")
        def fail_outer_commit(current):
            if not current.in_nested_transaction():
                raise RuntimeError("simulated final commit failure")

        with self.assertRaisesRegex(RuntimeError, "final commit failure"):
            import_contacts(session, status_workbook([("Sam", "sam", "new")]), "contacts.xlsx")
        session.rollback()
        for model in (Company, Contact, ContactRoute):
            self.assertEqual(session.exec(select(model)).all(), [])

    def namesake_session(self, order):
        session = self.new_session()
        for key in order:
            session.add(Company(id=key, name="Twin", customer_library="terminal" if key == "T" else "dealer"))
            session.flush()
        session.add_all([
            Contact(id=1, company_id="D", full_name="Pat", email="dealer@handoff.example.org"),
            Contact(id=2, company_id="T", full_name="Pat", email="Terminal@handoff.example.org"),
        ])
        session.commit()
        return session

    def test_namesake_company_uses_the_known_email_in_either_order(self):
        for order in ("DT", "TD"):
            for emails in ("terminal@handoff.example.org", "other@handoff.example.org, terminal@handoff.example.org"):
                with self.subTest(order=order, emails=emails):
                    session = self.namesake_session(order)
                    book = Workbook()
                    book.active.append(["company", "full_name", "email", "country"])
                    book.active.append(["Twin", "Pat", emails, "NZ"])
                    data = BytesIO()
                    book.save(data)
                    report = import_contacts(session, data.getvalue(), "names.xlsx")
                    self.assertEqual(report["contact_ids"], [2])
                    self.assertIsNone(session.get(Company, "D").country)
                    self.assertEqual(session.get(Company, "T").country, "NZ")
                    self.assertEqual(set(session.exec(select(ContactRoute.contact_id))), {2})

    def test_ambiguous_company_rolls_back_earlier_rows_and_supplemental_routes(self):
        for email, phone in [
            ("fresh@handoff.example.org", ""),
            ("dealer@handoff.example.org, terminal@handoff.example.org", ""),
            ("", "+1 202 555 0123"),
        ]:
            with self.subTest(email=email, phone=phone):
                session = self.namesake_session("DT")
                book = Workbook()
                book.active.append(["company", "full_name", "email", "phone"])
                book.active.append(["Unrelated", "Sam", "sam@handoff.example.org", ""])
                book.active.append(["Twin", "Pat", email, phone])
                data = BytesIO()
                book.save(data)
                with self.assertRaisesRegex(ValueError, "Twin"):
                    import_contacts(session, data.getvalue(), "names.xlsx")
                session.commit()
                self.assertEqual(set(session.exec(select(Company.id))), {"D", "T"})
                self.assertEqual(set(session.exec(select(Contact.id))), {1, 2})
                self.assertFalse(session.exec(select(ContactRoute)).all())

    def test_import_checks_only_referenced_email_owners_and_rolls_back_conflicts(self):
        for ambiguous in (False, True):
            with self.subTest(ambiguous=ambiguous):
                session = self.new_session()
                session.add_all([
                    Company(id="A", name="Pair"), Company(id="B", name="Other"),
                    Contact(id=1, company_id="B", email="SAM@handoff.example.org", status="unsubscribed"),
                ])
                if ambiguous:
                    session.add(Contact(id=2, company_id="A", email="sam@handoff.example.org"))
                session.commit()
                report = import_contacts(session, status_workbook([("Ann", "ann", "new")]), "first.xlsx")
                self.assertEqual(report["created_contacts"], 1)
                before = set(session.exec(select(Contact.email)))
                session.get(Company, "A").priority = "A"
                if ambiguous:
                    session.flush()  # An existing SQLite transaction must not be restarted.
                payload = status_workbook([("Pat", "pat", "new"), ("Sam", "sam", "new")])
                with self.assertRaisesRegex(ValueError, "sam@handoff.example.org"):
                    import_contacts(session, payload, "next.xlsx")
                session.commit()
                self.assertEqual(set(session.exec(select(Contact.email))), before)
                self.assertEqual(session.get(Company, "A").priority, "A")
                self.assertEqual(session.exec(select(ContactRoute.route_value)).all(), ["ann@handoff.example.org"])
                self.assertEqual(session.get(Contact, 1).status, "unsubscribed")

    def test_mixed_status_for_one_email_only_blocks_that_address_in_this_workbook(self):
        rows = [("Sam", "shared", "new"), ("Sam", "SHARED", "unsubscribed")]
        for order in (rows, rows[::-1]):
            with self.subTest(order=order):
                session = self.new_session()
                payload = status_workbook([*order, ("Ann", "peer", "new")])
                report = import_contacts(session, payload, "edited.xlsx")
                self.assertEqual(report["skipped"], {"protected_status": 1, "protected_email_conflict": 1})
                peer = session.exec(select(Contact)).one()
                self.assertEqual(peer.email, "peer@handoff.example.org")
                self.assertEqual(report["contact_ids"], [peer.id])
                self.assertEqual(session.exec(select(Suppression)).all(), [])
                later = import_contacts(session, status_workbook(rows[:1]), "later.xlsx")
                self.assertEqual(later["created_contacts"], 1)

    def test_only_mixed_status_rows_leave_no_importable_contacts(self):
        session = self.new_session()
        payload = status_workbook([("Sam", "shared", "new"), ("Sam", "shared", "unsubscribed")])
        with self.assertRaisesRegex(ValueError, "No importable email addresses"):
            import_contacts(session, payload, "edited.xlsx")
        self.assertEqual(session.exec(select(Contact)).all(), [])

    def test_protected_mailboxes_are_matched_individually_after_normalization(self):
        domain = "@handoff.example.org"
        rows = [
            ("Pat", f"bad@@alice{domain}; ce\u0301line{domain}; info", "paused"),
            ("Pat", f"céline{domain}; alice{domain}; other{domain}; sales{domain}; info", "new"),
        ]
        for order in (rows, rows[::-1]):
            with self.subTest(order=order):
                session = self.new_session()
                report = import_contacts(session, status_workbook(order), "mixed.xlsx")
                self.assertEqual(report["skipped"], {"protected_status": 1, "protected_email_conflict": 1})
                self.assertEqual([session.get(Contact, i).email for i in report["contact_ids"]],
                                 ["alice" + domain, "sales" + domain])
                self.assertEqual(set(session.exec(select(ContactRoute.route_value)).all()),
                                 {"alice" + domain, "other" + domain, "sales" + domain})

    def test_invalid_addresses_do_not_create_status_conflicts(self):
        rows = [("Pat", local, status) for local in ("bad@@alice", "noreply") for status in ("paused", "new")]
        session = self.new_session()
        report = import_contacts(session, status_workbook([*rows, ("Alex", "alice", "new")]), "mixed.xlsx")
        self.assertEqual(report["skipped"], {"protected_status": 2, "invalid_email": 2})
        self.assertEqual(session.exec(select(Contact.email)).all(), ["alice@handoff.example.org"])

    def test_protected_name_match_uses_the_normalized_historical_address(self):
        session = self.new_session()
        import_contacts(session, status_workbook([("Pat", "céline", "new")]), "initial.xlsx")
        old = session.exec(select(Contact)).one()
        old.email = "ce\u0301line@handoff.example.org"
        session.commit()
        payload = status_workbook([("Pat", "other", "new"), ("Pat", "céline", "paused")])
        report = import_contacts(session, payload, "later.xlsx")
        self.assertEqual([session.get(Contact, i).email for i in report["contact_ids"]], ["other@handoff.example.org"])
        self.assertEqual(old.email, "ce\u0301line@handoff.example.org")

    def test_same_name_cannot_select_a_protected_historical_email(self):
        for previous in ("active", "unsubscribed"):
            with self.subTest(previous=previous):
                session = self.new_session()
                original = status_workbook([("Sam", "original", "new")])
                import_contacts(session, original, "first.xlsx")
                old = session.exec(select(Contact)).one()
                old.status = previous
                session.commit()
                rows = [("Sam", "other", "new"), ("Sam", "original", "unsubscribed")]
                for order in (rows, rows[::-1]):
                    report = import_contacts(session, status_workbook(order), "next.xlsx")
                    self.assertEqual(len(report["contact_ids"]), 1)
                    new = session.get(Contact, report["contact_ids"][0])
                    self.assertEqual(new.email, "other@handoff.example.org")
                    self.assertEqual((old.email, old.status), ("original@handoff.example.org", previous))
                    self.assertEqual(len(session.exec(select(Contact)).all()), 2)
                    self.assertEqual(session.exec(select(ContactRoute.route_value).where(
                        ContactRoute.contact_id == old.id)).all(), [old.email])

    def test_ordinary_sheets_still_merge_even_with_matching_names_or_headers(self):
        ordinary = ("company", "full_name", "email")
        for options in ({"first": "Dealers"}, {"second": "Partners"},
                        {"ready": ordinary}, {"excluded": ordinary}):
            with self.subTest(options=options):
                session = self.new_session()
                report = import_contacts(session, workbook(**options), "partners.xlsx")
                self.assertEqual(report["valid_sheets"], 2)
                emails = {session.get(Contact, i).email for i in report["contact_ids"]}
                self.assertEqual(emails, {"ann@handoff.example.org", "ben@handoff.example.org"})
