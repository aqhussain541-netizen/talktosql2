import xml.etree.ElementTree as ET


def test_whatsapp_webhook_reuses_existing_chat_flow(client, db_session, monkeypatch):
    from app.models import Connection, User

    user = User(email="bridge@example.com", name="Bridge", password_hash="unused", group="admin")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    connection = Connection(
        owner_id=user.id,
        name="Demo DB",
        db_type="sqlite",
        database="demo",
        username="",
        encrypted_password="",
        status="connected",
    )
    db_session.add(connection)
    db_session.commit()
    db_session.refresh(connection)

    def fake_chat_query(payload, current_user, db):
        return {
            "answer": "Handled via bridge",
            "rows": [],
            "columns": [],
            "sql": "SELECT 1",
            "query_log_id": 1,
        }

    monkeypatch.setattr("app.main.chat_query", fake_chat_query)

    response = client.post(
        "/whatsapp",
        data={
            "Body": "Show me sales",
            "From": "whatsapp:+15551234567",
            "To": "whatsapp:+15557654321",
            "connection_id": str(connection.id),
        },
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")

    xml = ET.fromstring(response.text)
    message = xml.find("./Message")
    assert message is not None
    assert "Handled via bridge" in message.text


def test_whatsapp_webhook_uses_explicit_user_id(client, db_session, monkeypatch):
    from app.models import Connection, User

    owner = User(email="owner@example.com", name="Owner", password_hash="unused", group="admin")
    db_session.add(owner)
    db_session.commit()
    db_session.refresh(owner)

    connection = Connection(
        owner_id=owner.id,
        name="Demo DB",
        db_type="sqlite",
        database="demo",
        username="",
        encrypted_password="",
        status="connected",
    )
    db_session.add(connection)
    db_session.commit()
    db_session.refresh(connection)

    target_user = User(email="target@example.com", name="Target", password_hash="unused", group="user")
    db_session.add(target_user)
    db_session.commit()
    db_session.refresh(target_user)

    seen_user_ids = []

    def fake_chat_query(payload, current_user, db):
        seen_user_ids.append(current_user.id)
        return {"answer": "ok", "rows": [], "columns": [], "sql": "SELECT 1", "query_log_id": 1}

    monkeypatch.setattr("app.main.chat_query", fake_chat_query)

    response = client.post(
        "/whatsapp",
        data={
            "Body": "Hello",
            "From": "whatsapp:+15551234567",
            "To": "whatsapp:+15557654321",
            "connection_id": str(connection.id),
            "user_id": str(target_user.id),
        },
    )

    assert response.status_code == 200
    assert seen_user_ids == [target_user.id]


def test_whatsapp_admin_mapping_endpoint(client, admin_token):
    response = client.get(
        "/admin/whatsapp-mappings",
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert response.status_code == 200

    # Map to the admin's own user id — guaranteed to exist and be in the same
    # org as the caller (a hardcoded id=1 is fragile/order-dependent across
    # the whole test session and, post multi-tenancy, correctly 404s if it
    # happens to belong to a different organization).
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {admin_token}"})
    assert me.status_code == 200
    own_user_id = me.json()["id"]

    response = client.post(
        "/admin/whatsapp-mappings",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"sender": "whatsapp:+15551234567", "user_id": own_user_id},
    )

    assert response.status_code == 200
    assert response.json()["sender"] == "whatsapp:+15551234567"


def test_whatsapp_webhook_uses_transcribed_voice_message(client, db_session, monkeypatch):
    from app.models import Connection, User

    user = User(email="voice@example.com", name="Voice", password_hash="unused", group="admin")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    connection = Connection(
        owner_id=user.id,
        name="Demo DB",
        db_type="sqlite",
        database="demo",
        username="",
        encrypted_password="",
        status="connected",
    )
    db_session.add(connection)
    db_session.commit()
    db_session.refresh(connection)

    seen_questions = []

    def fake_chat_query(payload, current_user, db):
        seen_questions.append(payload.question)
        return {"answer": "Handled via voice", "rows": [], "columns": [], "sql": "SELECT 1", "query_log_id": 1}

    monkeypatch.setattr("app.main.chat_query", fake_chat_query)
    monkeypatch.setattr("app.main._transcribe_whatsapp_audio", lambda media_url: "salary details dikhao")

    response = client.post(
        "/whatsapp",
        data={
            "Body": "",
            "From": "whatsapp:+15551234567",
            "To": "whatsapp:+15557654321",
            "MediaUrl0": "https://example.com/audio.ogg",
            "MediaContentType0": "audio/ogg",
            "connection_id": str(connection.id),
        },
    )

    assert response.status_code == 200
    assert seen_questions == ["salary details dikhao"]


def test_whatsapp_webhook_uses_twilios_speech_result(client, db_session, monkeypatch):
    from app.models import Connection, User

    user = User(email="speech@example.com", name="Speech", password_hash="unused", group="admin")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    connection = Connection(
        owner_id=user.id,
        name="Demo DB",
        db_type="sqlite",
        database="demo",
        username="",
        encrypted_password="",
        status="connected",
    )
    db_session.add(connection)
    db_session.commit()
    db_session.refresh(connection)

    seen_questions = []

    def fake_chat_query(payload, current_user, db):
        seen_questions.append(payload.question)
        return {"answer": "Handled via speech", "rows": [], "columns": [], "sql": "SELECT 1", "query_log_id": 1}

    monkeypatch.setattr("app.main.chat_query", fake_chat_query)

    response = client.post(
        "/whatsapp",
        data={
            "Body": "",
            "From": "whatsapp:+15551234567",
            "To": "whatsapp:+15557654321",
            "SpeechResult": "show teachers salary",
            "connection_id": str(connection.id),
        },
    )

    assert response.status_code == 200
    assert seen_questions == ["show teachers salary"]


def test_whatsapp_webhook_returns_friendly_error_message_on_failure(client, monkeypatch):
    def fake_chat_query(payload, current_user, db):
        raise RuntimeError("boom")

    monkeypatch.setattr("app.main.chat_query", fake_chat_query)

    response = client.post(
        "/whatsapp",
        data={
            "Body": "Hello",
            "From": "whatsapp:+15551234567",
            "To": "whatsapp:+15557654321",
        },
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")

    xml = ET.fromstring(response.text)
    message = xml.find("./Message")
    assert message is not None
    assert "Sorry" in message.text


def test_whatsapp_unknown_sender_is_provisioned_as_unprivileged_member(client, db_session, monkeypatch):
    """
    Regression test for a critical bug: _resolve_whatsapp_user used to
    auto-provision any never-seen-before WhatsApp sender as group="admin" —
    a full admin account with zero authentication. It must now default to
    the unprivileged member role, scoped to the connection's organization.
    """
    from app.models import Connection, User

    owner = User(email="regression_owner@example.com", name="Owner", password_hash="unused", group="admin", role="org_admin")
    db_session.add(owner)
    db_session.commit()
    db_session.refresh(owner)

    connection = Connection(
        owner_id=owner.id, name="Regression DB", db_type="sqlite", database="regression",
        username="", encrypted_password="", status="connected", organization_id=owner.organization_id,
    )
    db_session.add(connection)
    db_session.commit()
    db_session.refresh(connection)

    def fake_chat_query(payload, current_user, db):
        return {"answer": "ok", "rows": [], "columns": [], "sql": "SELECT 1", "query_log_id": 1}

    monkeypatch.setattr("app.main.chat_query", fake_chat_query)

    never_seen_sender = "whatsapp:+15559990000"
    response = client.post(
        "/whatsapp",
        data={
            "Body": "hello",
            "From": never_seen_sender,
            "To": "whatsapp:+15557654321",
            "connection_id": str(connection.id),
        },
    )
    assert response.status_code == 200

    bridge_email = "whatsapp_whatsapp_15559990000@local.invalid"
    provisioned = db_session.query(User).filter(User.email == bridge_email).first()
    assert provisioned is not None
    assert provisioned.group == "user"
    assert provisioned.role == "member"
    assert provisioned.organization_id == connection.organization_id


def test_whatsapp_routes_by_organization_whatsapp_number(client, db_session, monkeypatch):
    """Once ANY organization has a whatsapp_number configured, inbound
    messages route by matching the Twilio "To" number to the right org's
    connection — and an unmatched number must be rejected, not silently
    fall through to a different org's data."""
    from app.models import Connection, User, Organization

    org_a = Organization(name="Routing Org A", slug=f"routing-org-a-{id(db_session)}")
    org_b = Organization(name="Routing Org B", slug=f"routing-org-b-{id(db_session)}")
    db_session.add(org_a)
    db_session.add(org_b)
    db_session.commit()
    db_session.refresh(org_a)
    db_session.refresh(org_b)
    org_a.whatsapp_number = "+15551110000"
    org_b.whatsapp_number = "+15552220000"
    db_session.commit()

    conn_a = Connection(name="A DB", db_type="sqlite", database="a_db", username="", encrypted_password="",
                          status="connected", organization_id=org_a.id)
    conn_b = Connection(name="B DB", db_type="sqlite", database="b_db", username="", encrypted_password="",
                          status="connected", organization_id=org_b.id)
    db_session.add(conn_a)
    db_session.add(conn_b)
    db_session.commit()
    db_session.refresh(conn_a)
    db_session.refresh(conn_b)

    seen_connection_ids = []

    def fake_chat_query(payload, current_user, db):
        seen_connection_ids.append(payload.connection_id)
        return {"answer": "ok", "rows": [], "columns": [], "sql": "SELECT 1", "query_log_id": 1}

    monkeypatch.setattr("app.main.chat_query", fake_chat_query)

    # Message to org A's number routes to org A's connection.
    r1 = client.post("/whatsapp", data={"Body": "hi", "From": "whatsapp:+15550001111", "To": "whatsapp:+15551110000"})
    assert r1.status_code == 200
    assert seen_connection_ids[-1] == conn_a.id

    # Message to an unrecognized number is rejected, not routed to org B (or anywhere).
    r2 = client.post("/whatsapp", data={"Body": "hi", "From": "whatsapp:+15550001111", "To": "whatsapp:+19999999999"})
    assert r2.status_code == 200
    xml = ET.fromstring(r2.text)
    assert "no database connection" in xml.find("./Message").text.lower()
