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

    response = client.post(
        "/admin/whatsapp-mappings",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"sender": "whatsapp:+15551234567", "user_id": 1},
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
