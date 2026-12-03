"""
test_simulation.py — Автотести (pytest) для математичного ядра та REST API.

Запуск:
    python -m pytest -v
"""

import pytest
from fastapi.testclient import TestClient

from simulation import simulate, ApplianceInput
from main import app


# ============================================================
# 1. ЮНІТ-ТЕСТИ МАТЕМАТИЧНОГО ЯДРА (simulate)
# ============================================================

def test_empty_appliances():
    """Порожній список приладів повертає нульове споживання без перевантажень."""
    res = simulate([], max_power_watt=3680)
    assert res.hourly_watt == [0.0] * 24
    assert res.hourly_kwh == [0.0] * 24
    assert res.hourly_cost == [0.0] * 24
    assert res.total_kwh == 0.0
    assert res.total_cost == 0.0
    assert res.peak_watt == 0.0
    assert res.overload_hours == []
    assert res.per_appliance == []


def test_day_vs_night_tariffs():
    """Перевірка двозонного тарифу: ніч (23..6) та день (7..22)."""
    appliances = [
        ApplianceInput(
            name="Обігрівач",
            power_watt=1000,
            schedule=[2, 12],  # 02:00 — ніч, 12:00 — день
            quantity=1,
            is_cyclic=False,
            duty_cycle=1.0,
        )
    ]
    res = simulate(appliances, max_power_watt=5000, day_rate=4.32, night_rate=2.16)
    assert res.hourly_kwh[2] == 1.0
    assert res.hourly_kwh[12] == 1.0
    assert res.hourly_cost[2] == pytest.approx(2.16)
    assert res.hourly_cost[12] == pytest.approx(4.32)
    assert res.total_kwh == pytest.approx(2.0)
    assert res.total_cost == pytest.approx(6.48)


def test_cyclic_appliance_duty_cycle():
    """Циклічний прилад (холодильник) враховує коефіцієнт duty_cycle."""
    fridge = ApplianceInput(
        name="Холодильник",
        power_watt=150,
        schedule=list(range(24)),
        quantity=1,
        is_cyclic=True,
        duty_cycle=0.35,
    )
    res = simulate([fridge], max_power_watt=3680, day_rate=4.0, night_rate=2.0)
    # 150 * 0.35 = 52.5 Вт щогодини
    assert all(w == pytest.approx(52.5) for w in res.hourly_watt)
    # За 24 години: 52.5 * 24 / 1000 = 1.26 кВт·год
    assert res.total_kwh == pytest.approx(1.26)


def test_quantity_multiplier():
    """Кількість приладів (quantity > 1) пропорційно масштабує споживання."""
    lamps = ApplianceInput(
        name="Освітлення",
        power_watt=100,
        schedule=[18, 19, 20],
        quantity=5,
    )
    res = simulate([lamps], max_power_watt=3680)
    assert res.hourly_watt[18] == pytest.approx(500.0)
    assert res.hourly_watt[19] == pytest.approx(500.0)
    assert res.hourly_watt[20] == pytest.approx(500.0)
    assert res.hourly_watt[17] == 0.0
    assert res.total_kwh == pytest.approx(1.5)


def test_overload_detection():
    """Перевірка фіксації перевантаження мережі, коли сумарна потужність > ліміту."""
    appliances = [
        ApplianceInput(name="Бойлер", power_watt=2000, schedule=[18, 19]),
        ApplianceInput(name="Пральна машина", power_watt=2200, schedule=[19, 20]),
    ]
    res = simulate(appliances, max_power_watt=3680)
    assert res.peak_watt == pytest.approx(4200.0)
    assert res.peak_hour == 19
    assert len(res.overload_hours) == 1
    assert res.overload_hours[0]["hour"] == 19
    assert res.overload_hours[0]["total_watt"] == pytest.approx(4200.0)
    assert res.overload_hours[0]["excess_watt"] == pytest.approx(520.0)


def test_duplicate_hours_deduplicated():
    """Дублікати годин у розкладі не повинні подвоювати споживання."""
    app_in = ApplianceInput(name="Бойлер", power_watt=2000, schedule=[6, 6, 6])
    res = simulate([app_in], max_power_watt=5000)
    assert res.hourly_watt[6] == pytest.approx(2000.0)
    assert res.total_kwh == pytest.approx(2.0)


def test_invalid_inputs_raise_value_error():
    """Некоректні години або параметри мають викликати ValueError."""
    with pytest.raises(ValueError):
        simulate([ApplianceInput(name="Тест", power_watt=100, schedule=[24])])
    with pytest.raises(ValueError):
        simulate([ApplianceInput(name="Тест", power_watt=100, schedule=[-1])])
    with pytest.raises(ValueError):
        simulate([ApplianceInput(name="Тест", power_watt=-50, schedule=[1])])
    with pytest.raises(ValueError):
        simulate([ApplianceInput(name="Тест", power_watt=100, schedule=[1], duty_cycle=1.5)])


# ============================================================
# 2. ІНТЕГРАЦІЙНІ ТЕСТИ REST API (FastAPI + SQLite)
# ============================================================

def test_api_catalog_and_simulation():
    with TestClient(app) as client:
        # 1. Каталог
        r_cat = client.get("/api/catalog")
        assert r_cat.status_code == 200
        catalog = r_cat.json()
        assert len(catalog) >= 10

        # 2. Коректна симуляція
        payload = {
            "appliances": [
                {"name": "Бойлер", "power_watt": 2000, "schedule": [6, 7], "quantity": 1},
            ],
            "max_power_watt": 3680,
            "day_rate": 4.32,
            "night_rate": 2.16,
        }
        r_sim = client.post("/api/simulate", json=payload)
        assert r_sim.status_code == 200
        data = r_sim.json()
        assert data["total_kwh"] == pytest.approx(4.0)
        # 06:00 (ніч 2.16 * 2) + 07:00 (день 4.32 * 2) = 4.32 + 8.64 = 12.96
        assert data["total_cost"] == pytest.approx(12.96)


def test_api_validation_rejects_invalid_hours_and_huge_schedule():
    with TestClient(app) as client:
        # Година 25 за межами 0..23
        bad_hour = {
            "appliances": [{"name": "Тест", "power_watt": 100, "schedule": [25]}],
            "max_power_watt": 3680,
        }
        assert client.post("/api/simulate", json=bad_hour).status_code == 422

        # Занадто великий масив schedule (> 24 елементів)
        huge_schedule = {
            "appliances": [{"name": "Тест", "power_watt": 100, "schedule": list(range(30))}],
            "max_power_watt": 3680,
        }
        assert client.post("/api/simulate", json=huge_schedule).status_code == 422


def test_api_houses_and_appliances_crud():
    with TestClient(app) as client:
        # Створення будинку
        r_create = client.post("/api/houses", json={
            "name": "Тестовий дім",
            "address": "вул. Наукова, 1",
            "voltage": 230,
            "amps": 20,
            "day_rate": 4.32,
            "night_rate": 2.16,
        })
        assert r_create.status_code == 200
        house = r_create.json()
        house_id = house["id"]
        assert house["max_power_watt"] == 4600.0

        # Додавання приладу до будинку
        r_app = client.post(f"/api/houses/{house_id}/appliances", json={
            "catalog_id": 1,
            "custom_name": "Бойлер кухня",
            "custom_power": 1500,
            "quantity": 1,
            "schedule": [6, 7],
            "enabled": True,
        })
        assert r_app.status_code == 200
        app_data = r_app.json()
        app_id = app_data["id"]
        assert app_data["name"] == "Бойлер кухня"
        assert app_data["power"] == 1500

        # Симуляція будинку з БД
        r_hsim = client.get(f"/api/houses/{house_id}/simulate")
        assert r_hsim.status_code == 200
        assert r_hsim.json()["total_kwh"] == pytest.approx(3.0)

        # Оновлення приладу (вимкнення)
        r_upd = client.put(f"/api/houses/{house_id}/appliances/{app_id}", json={"enabled": False})
        assert r_upd.status_code == 200
        assert r_upd.json()["enabled"] is False

        # Після вимкнення споживання = 0
        r_hsim2 = client.get(f"/api/houses/{house_id}/simulate")
        assert r_hsim2.json()["total_kwh"] == 0.0

        # Видалення приладу та будинку
        assert client.delete(f"/api/houses/{house_id}/appliances/{app_id}").status_code == 200
        assert client.delete(f"/api/houses/{house_id}").status_code == 200


def test_smart_optimizer_shifts_to_night_and_eliminates_overload():
    """Перевірка POST /api/optimize: перенесення гнучких приладів на нічний тариф без перевантажень."""
    with TestClient(app) as client:
        payload = {
            "appliances": [
                {"id": 1, "name": "Бойлер 80л", "power_watt": 2000, "schedule": [6, 7, 18, 19, 20], "quantity": 1, "is_cyclic": False, "duty_cycle": 1.0},
                {"id": 2, "name": "Холодильник", "power_watt": 150, "schedule": list(range(24)), "quantity": 1, "is_cyclic": True, "duty_cycle": 0.35},
                {"id": 3, "name": "Освітлення (кімната)", "power_watt": 100, "schedule": [18, 19, 20, 21, 22], "quantity": 5, "is_cyclic": False, "duty_cycle": 1.0},
                {"id": 4, "name": "Пральна машина", "power_watt": 2200, "schedule": [18, 19], "quantity": 1, "is_cyclic": True, "duty_cycle": 0.65},
            ],
            "max_power_watt": 3680,
            "day_rate": 4.32,
            "night_rate": 2.16,
        }
        r = client.post("/api/optimize", json=payload)
        assert r.status_code == 200
        data = r.json()
        # До оптимізації о 18:00 та 19:00 було перевантаження (2000 + 52.5 + 500 + 1430 = 3982.5 Вт > 3680 Вт)
        assert data["before"]["overload_count"] == 2
        # Після оптимізації перевантажень 0 і вартість суттєво менша
        assert data["after"]["overload_count"] == 0
        assert data["after"]["total_cost"] < data["before"]["total_cost"]
        assert data["saved_monthly_uah"] > 500


def test_outage_hours_and_ecoflow_sizing():
    """Перевірка розрахунку відключень (ГПВ), підбору EcoFlow та окупності лічильника/СЕС."""
    appliances = [
        ApplianceInput(name="Холодильник", power_watt=150, schedule=list(range(24)), is_cyclic=True, duty_cycle=0.35),
        ApplianceInput(name="Комп'ютер (ПК)", power_watt=350, schedule=[10, 11, 12, 13]),
        ApplianceInput(name="Бойлер", power_watt=2000, schedule=[6, 7]),
    ]
    res = simulate(appliances, max_power_watt=3680, day_rate=4.32, night_rate=2.16, outage_hours=[10, 11, 12])
    assert res.outage_hours == [10, 11, 12]
    # За 3 години відключення: (52.5 + 350) * 3 = 1207.5 Вт·год (1.208 кВт·год)
    assert res.outage_backup["unserved_kwh"] == pytest.approx(1.208, abs=0.01)
    # Рекомендована ємність із +20% запасу = 1449 Вт·год, інвертор = 503 Вт -> DELTA Pro
    assert res.outage_backup["recommended_wh"] > 1200
    assert res.outage_backup["recommended_inverter_watt"] > 400
    assert "EcoFlow" in res.outage_backup["recommended_model"]
    assert res.hourly_watt[10] == 0.0  # Під час відключення мережеве споживання 0
    assert res.tariff_comparison["payback_months_2zone"] is not None
    assert res.tariff_comparison["solar_1_5kw_monthly_save_uah"] > 0


def test_house_preset_endpoint():
    """Перевірка POST /api/houses/{id}/preset для швидких сценаріїв."""
    with TestClient(app) as client:
        r_house = client.post("/api/houses", json={"name": "Пресет-тест", "address": "вул. Тестова"})
        assert r_house.status_code == 200
        hid = r_house.json()["id"]

        try:
            for preset_name, expected_sub in [("winter", "Обігрівач"), ("summer", "Кондиціонер"), ("eco", "Бойлер")]:
                r_p = client.post(f"/api/houses/{hid}/preset", json={"preset": preset_name})
                assert r_p.status_code == 200
                names = [a["name"] for a in r_p.json()["appliances"]]
                assert any(expected_sub in n for n in names)
        finally:
            assert client.delete(f"/api/houses/{hid}").status_code == 200


def test_multi_user_account_isolation():
    """Кожен користувач бачить лише свої будинки і не має доступу до чужих."""
    import uuid
    suffix = uuid.uuid4().hex[:8]
    u1_name = f"user1_{suffix}"
    u2_name = f"user2_{suffix}"

    with TestClient(app) as client:
        # Реєструємо двох різних користувачів
        r1 = client.post("/api/auth/register", json={"name": "Іван", "username": u1_name, "password": "secret1"})
        assert r1.status_code == 200
        tok1 = r1.json()["token"]
        h1_headers = {"Authorization": f"Bearer {tok1}"}

        r2 = client.post("/api/auth/register", json={"name": "Олена", "username": u2_name, "password": "secret2"})
        assert r2.status_code == 200
        tok2 = r2.json()["token"]
        h2_headers = {"Authorization": f"Bearer {tok2}"}

        # Кожен бачить лише свій будинок
        houses1 = client.get("/api/houses", headers=h1_headers).json()
        houses2 = client.get("/api/houses", headers=h2_headers).json()
        assert len(houses1) == 1
        assert len(houses2) == 1
        assert houses1[0]["id"] != houses2[0]["id"]
        assert "Іван" in houses1[0]["name"]
        assert "Олена" in houses2[0]["name"]

        # user2 не може змінити або видалити будинок user1
        hid1 = houses1[0]["id"]
        assert client.put(f"/api/houses/{hid1}", json={"name": "Злам"}, headers=h2_headers).status_code == 404
        assert client.delete(f"/api/houses/{hid1}", headers=h2_headers).status_code == 404

        # Перевірка входу та оновлення імені профілю
        r_login = client.post("/api/auth/login", json={"username": u1_name, "password": "secret1"})
        assert r_login.status_code == 200
        tok1_new = r_login.json()["token"]
        r_upd_me = client.put("/api/auth/me", json={"name": "Іван Петренко"}, headers={"Authorization": f"Bearer {tok1_new}"})
        assert r_upd_me.status_code == 200
        assert r_upd_me.json()["name"] == "Іван Петренко"

        # Підроблений токен відхиляється з 401
        assert client.get("/api/houses", headers={"Authorization": "Bearer invalid.token"}).status_code == 401


def test_guest_account_empty_and_deleted_on_close_or_logout():
    """
    Гостьовий акаунт має бути повністю пустим (0 приладів, 0 кВт·год),
    не дозволяти вхід за паролем і повністю видалятись із БД при виході або закритті сайту (sendBeacon).
    """
    from database import SessionLocal, User, House, HouseAppliance

    with TestClient(app) as client:
        r_guest = client.post("/api/auth/guest")
        assert r_guest.status_code == 200
        g_data = r_guest.json()
        token = g_data["token"]
        guest_user = g_data["user"]
        guest_id = guest_user["id"]
        assert guest_user["is_guest"] is True
        headers = {"Authorization": f"Bearer {token}"}

        # 1. Будинок гостя повністю пустий (жодного бойлера чи холодильника)
        houses = client.get("/api/houses", headers=headers).json()
        assert len(houses) == 1
        hid = houses[0]["id"]
        assert houses[0]["appliances"] == []

        sim_res = client.get(f"/api/houses/{hid}/simulate", headers=headers).json()
        assert sim_res["total_kwh"] == 0.0
        assert sim_res["total_cost"] == 0.0

        # 2. Гість додає прилад під час сеансу
        r_add = client.post(
            f"/api/houses/{hid}/appliances",
            json={"catalog_id": 1, "quantity": 1, "schedule": [10, 11], "enabled": True},
            headers=headers,
        )
        assert r_add.status_code == 200
        aid = r_add.json()["id"]

        # 3. Зайти на гостьовий логін через звичайну форму входу неможливо
        r_login = client.post("/api/auth/login", json={"username": guest_user["username"], "password": "guest_ephemeral"})
        assert r_login.status_code == 401

        # 4. Закриття вкладки (navigator.sendBeacon шле text/plain без заголовка Authorization)
        r_beacon = client.post(
            "/api/auth/logout",
            content=f'{{"token": "{token}"}}',
            headers={"Content-Type": "text/plain;charset=UTF-8"},
        )
        assert r_beacon.status_code == 200
        assert r_beacon.json()["deleted_guest"] is True

        # 5. Доступ за цим токеном більше неможливий (401), а записи в БД каскадно видалені
        assert client.get("/api/auth/me", headers=headers).status_code == 401
        assert client.get("/api/houses", headers=headers).status_code == 401

        db = SessionLocal()
        try:
            assert db.query(User).filter(User.id == guest_id).first() is None
            assert db.query(House).filter(House.id == hid).first() is None
            assert db.query(HouseAppliance).filter(HouseAppliance.id == aid).first() is None
        finally:
            db.close()


def test_sixty_concurrent_guests_and_auto_cleanup():
    """
    Перевірка одночасного входу 60 гостей (більше 50 за вимогою) без колізій і блокувань БД,
    а також повного очищення бази даних після їх виходу та по таймауту.
    """
    from concurrent.futures import ThreadPoolExecutor
    import time
    from database import SessionLocal, User, House, cleanup_expired_guests

    num_guests = 60

    with TestClient(app) as client:
        def spawn_one(_i: int):
            r = client.post("/api/auth/guest")
            assert r.status_code == 200, r.text
            body = r.json()
            tok = body["token"]
            hs = client.get("/api/houses", headers={"Authorization": f"Bearer {tok}"})
            assert hs.status_code == 200
            houses = hs.json()
            assert len(houses) == 1
            assert houses[0]["appliances"] == []
            return tok, body["user"]["id"], houses[0]["id"]

        with ThreadPoolExecutor(max_workers=20) as pool:
            created = list(pool.map(spawn_one, range(num_guests)))

        assert len(created) == num_guests
        guest_ids = {uid for _, uid, _ in created}
        house_ids = {hid for _, _, hid in created}
        assert len(guest_ids) == num_guests  # Жодних колізій ID чи логінів

        # Перші 55 гостей виходять одночасно (частина кнопкою, частина через закриття сайту)
        def close_one(idx_item):
            idx, (tok, _uid, _hid) = idx_item
            if idx % 2 == 0:
                r = client.post("/api/auth/logout", headers={"Authorization": f"Bearer {tok}"})
            else:
                r = client.post("/api/auth/logout", content=f'{{"token":"{tok}"}}', headers={"Content-Type": "text/plain"})
            assert r.status_code == 200
            assert r.json()["deleted_guest"] is True

        with ThreadPoolExecutor(max_workers=20) as pool:
            list(pool.map(close_one, enumerate(created[:55])))

        # Останні 5 імітують аварійне вимкнення ПК без sendBeacon -> перевіряємо автоочищення TTL
        stale_ids = [uid for _, uid, _ in created[55:]]
        db = SessionLocal()
        try:
            old_ts = int(time.time()) - 10_000
            db.query(User).filter(User.id.in_(stale_ids)).update(
                {"created_at": old_ts, "last_seen_at": old_ts},
                synchronize_session=False,
            )
            db.commit()

            purged = cleanup_expired_guests(db, max_idle_seconds=7200)
            assert purged >= 5

            # Жодного з 60 тестових гостьових акаунтів або їхніх будинків у БД не залишилось
            remaining_users = db.query(User).filter(User.id.in_(guest_ids)).count()
            remaining_houses = db.query(House).filter(House.id.in_(house_ids)).count()
            assert remaining_users == 0
            assert remaining_houses == 0
        finally:
            db.close()


def test_katottg_vinnytsia_all_raions_and_villages():
    """Перевірка довідника КАТОТТГ: усі 6 районів та ~1500 сіл/міст Вінницької області доступні для вибору."""
    with TestClient(app) as client:
        oblasts = client.get("/api/geo/oblasts").json()
        assert len(oblasts) >= 20
        assert oblasts[0]["name"] == "Вінницька"
        assert oblasts[0]["has_live_gpv"] is True

        raions = client.get("/api/geo/raions?oblast=Вінницька").json()
        assert set(raions) == {
            "Вінницький", "Гайсинський", "Жмеринський",
            "Могилів-Подільський", "Тульчинський", "Хмільницький",
        }

        yakushyntsi = client.get("/api/geo/settlements?oblast=Вінницька&raion=Вінницький&q=Якушинці").json()
        assert any("Якушинці" in s for s in yakushyntsi)

        tulchyn = client.get("/api/geo/settlements?oblast=Вінницька&raion=Тульчинський&q=Вапнярка").json()
        assert any("Вапнярка" in s for s in tulchyn)


def test_live_voe_fact_auto_cancels_outage_at_14_01_and_remembers_village(monkeypatch):
    """
    Перевіряє головний кейс:
    1) О 13:50 Вінницяобленерго у `fact` передає відключення з 14:00 до 16:00 для черги 2.2 -> сайт сам ставить [14, 15].
    2) О 14:01 Вінницяобленерго скасовує відключення у `fact` ("yes") -> сайт сам прибирає [14, 15] і показує, що світло є!
    3) Запам'ятовує чергу села/вулиці для наступних жителів цієї локації.
    """
    from datetime import datetime
    import gpv_service
    import main as main_mod

    state_holder = {
        "slots_2_2": ["yes"] * 14 + ["no", "no"] + ["yes"] * 8,  # 14:00-16:00 вимкнено
        "slots_1_1": ["yes"] * 24,
        "now": datetime(2026, 11, 24, 13, 50, tzinfo=gpv_service.KYIV_TZ),
        "updated_at": "24.11.2026 13:41",
    }

    def fake_live_schedule(region: str = "vinnytsia", force_refresh: bool = False):
        queues = {q: ["yes"] * 24 for q in gpv_service.STANDARD_12_QUEUES}
        queues["2.2"] = list(state_holder["slots_2_2"])
        queues["1.1"] = list(state_holder["slots_1_1"])
        return {
            "region": region,
            "provider": "АТ «Вінницяобленерго» (e-svitlo.com.ua • fact)",
            "updated_at": state_holder["updated_at"],
            "queues": queues,
            "tomorrow_queues": {},
        }

    monkeypatch.setattr(gpv_service, "get_live_region_schedule", fake_live_schedule)
    monkeypatch.setattr(gpv_service, "kyiv_now", lambda: state_holder["now"])

    with TestClient(app) as client:
        r_guest = client.post("/api/auth/guest")
        tok = r_guest.json()["token"]
        headers = {"Authorization": f"Bearer {tok}"}
        hid = client.get("/api/houses", headers=headers).json()[0]["id"]

        try:
            # 1. Прив'язуємо с. Якушинці, вул. Шевченка, 12 до черги 2.2 о 13:50
            r_bind = client.post(
                f"/api/houses/{hid}/gpv-bind",
                json={
                    "oblast": "Вінницька",
                    "raion": "Вінницький",
                    "settlement": "с. Якушинці",
                    "street": "вул. Шевченка",
                    "house_num": "12",
                    "gpv_queue": "2.2",
                    "gpv_auto_sync": True,
                },
                headers=headers,
            )
            assert r_bind.status_code == 200
            bound = r_bind.json()
            assert "с. Якушинці" in bound["address"]
            assert bound["outage_hours"] == [14, 15]
            assert bound["live_gpv"]["has_power_now"] is True  # о 13:50 світло ще є

            # 2. О 14:01 Вінницяобленерго скасовує відключення 14:00-16:00 (слоти стають "yes"!)
            state_holder["now"] = datetime(2026, 11, 24, 14, 1, tzinfo=gpv_service.KYIV_TZ)
            state_holder["slots_2_2"] = ["yes"] * 24
            state_holder["updated_at"] = "24.11.2026 14:01"

            r_sync = client.get(f"/api/houses/{hid}/gpv-sync?force=true", headers=headers)
            assert r_sync.status_code == 200
            synced = r_sync.json()
            assert synced["outage_hours"] == []  # Відключення знято автоматично!
            assert synced["live_gpv"]["has_power_now"] is True
            assert synced["live_gpv"]["schedule_changed"] is True

            # 3. Перевірка пам'яті адреси: інший житель с. Якушинці автоматично отримує збережену чергу 2.2
            r_lookup = client.post(
                "/api/gpv/lookup",
                json={
                    "oblast": "Вінницька",
                    "raion": "Вінницький",
                    "settlement": "с. Якушинці",
                    "street": "вул. Шевченка",
                },
            )
            assert r_lookup.status_code == 200
            assert r_lookup.json()["remembered_queue"] == "2.2"
        finally:
            client.post("/api/auth/logout", headers=headers)


def test_inrush_current_warnings_detect_compressor_startup_surge():
    """
    Коли тривале навантаження нижче ліміту автомата (напр. 2400 Вт < 3680 Вт),
    але пусковий струм компресорного/моторного приладу (×2.5) перевищує ліміт,
    симулятор має повернути попередження в `inrush_warnings`.
    """
    appliances = [
        ApplianceInput(name="Бойлер", power_watt=2000, schedule=[18], is_cyclic=False, duty_cycle=1.0),
        ApplianceInput(name="Кондиціонер", power_watt=900, schedule=[18], is_cyclic=True, duty_cycle=0.5),
    ]
    # Тривале навантаження о 18:00: 2000 + 450 = 2450 Вт (< 3680 Вт -> overload_hours порожній)
    # Пусковий пік кондиціонера: 900 * 2.5 = 2250 Вт (додатково +1800 Вт) -> 2000 + 2250 = 4250 Вт (> 3680 Вт!)
    res = simulate(appliances, max_power_watt=3680)
    assert res.overload_hours == []
    assert len(res.inrush_warnings) == 1
    w = res.inrush_warnings[0]
    assert w["hour"] == 18
    assert w["steady_watt"] == pytest.approx(2450.0)
    assert w["surge_watt"] == pytest.approx(4250.0)
    assert w["trigger_appliance"] == "Кондиціонер"


def test_share_code_export_import_and_monthly_budget():
    """
    Перевірка створення короткого коду обміну ED-XXXX, читання знімка,
    імпорту конфігурації у пустий будинок іншого користувача та збереження monthly_budget_uah.
    """
    from database import SessionLocal, SharedConfig

    created_code = None
    with TestClient(app) as client:
        g1 = client.post("/api/auth/guest").json()
        h1_headers = {"Authorization": f"Bearer {g1['token']}"}
        hid1 = client.get("/api/houses", headers=h1_headers).json()[0]["id"]

        g2 = client.post("/api/auth/guest").json()
        h2_headers = {"Authorization": f"Bearer {g2['token']}"}
        hid2 = client.get("/api/houses", headers=h2_headers).json()[0]["id"]

        try:
            # Гість 1 налаштовує бюджет 1500 грн/міс, додає прилад та генерує код ED-XXXX
            r_bud = client.put(
                f"/api/houses/{hid1}",
                json={"monthly_budget_uah": 1500, "outage_hours": [10, 11]},
                headers=h1_headers,
            )
            assert r_bud.status_code == 200
            assert r_bud.json()["monthly_budget_uah"] == pytest.approx(1500.0)
            assert r_bud.json()["monthlyBudget"] == pytest.approx(1500.0)

            client.post(
                f"/api/houses/{hid1}/appliances",
                json={"catalog_id": 1, "custom_name": "Тестовий Бойлер QR", "custom_power": 1800, "quantity": 1, "schedule": [1, 2, 3]},
                headers=h1_headers,
            )

            r_share = client.post(f"/api/houses/{hid1}/share", headers=h1_headers)
            assert r_share.status_code == 200
            share_data = r_share.json()
            created_code = share_data["code"]
            assert created_code.startswith("ED-")
            assert share_data["appliances_count"] == 1

            # Публічний перегляд коду
            r_get = client.get(f"/api/share/{created_code.lower()}")
            assert r_get.status_code == 200
            assert r_get.json()["snapshot"]["monthly_budget_uah"] == pytest.approx(1500.0)

            # Гість 2 імпортує конфігурацію у свій пустий будинок за кодом ED-XXXX
            r_imp = client.post(f"/api/houses/{hid2}/import-share/{created_code}", headers=h2_headers)
            assert r_imp.status_code == 200
            imp_house = r_imp.json()
            assert imp_house["monthly_budget_uah"] == pytest.approx(1500.0)
            assert imp_house["outage_hours"] == [10, 11]
            assert len(imp_house["appliances"]) == 1
            assert imp_house["appliances"][0]["name"] == "Тестовий Бойлер QR"
            assert imp_house["appliances"][0]["power"] == 1800
        finally:
            client.post("/api/auth/logout", headers=h1_headers)
            client.post("/api/auth/logout", headers=h2_headers)
            if created_code:
                db = SessionLocal()
                try:
                    db.query(SharedConfig).filter(SharedConfig.code == created_code).delete()
                    db.commit()
                finally:
                    db.close()


def test_password_change_account_deletion_quotas_and_rate_limiting():
    """
    Перевірка зміни пароля (PUT /api/auth/password), квоти будинків (MAX_HOUSES_PER_USER = 10),
    захисту Rate Limiter (HTTP 429) та повного каскадного видалення постійного акаунта (DELETE /api/auth/me).
    """
    import uuid
    from security import rate_limiter

    uname = f"sec_user_{uuid.uuid4().hex[:8]}"
    with TestClient(app) as client:
        r_reg = client.post("/api/auth/register", json={"name": "Тарас", "username": uname, "password": "oldpassword"})
        assert r_reg.status_code == 200
        tok = r_reg.json()["token"]
        headers = {"Authorization": f"Bearer {tok}"}

        # 1. Невірний поточний пароль відхиляється (400)
        r_bad_pwd = client.put(
            "/api/auth/password",
            json={"current_password": "wrong", "new_password": "newpassword123"},
            headers=headers,
        )
        assert r_bad_pwd.status_code == 400

        # 2. Успішна зміна пароля та вхід із новим паролем
        r_ok_pwd = client.put(
            "/api/auth/password",
            json={"current_password": "oldpassword", "new_password": "newpassword123"},
            headers=headers,
        )
        assert r_ok_pwd.status_code == 200
        assert client.post("/api/auth/login", json={"username": uname, "password": "oldpassword"}).status_code == 401
        assert client.post("/api/auth/login", json={"username": uname, "password": "newpassword123"}).status_code == 200

        # 3. Перевірка квоти: не більше 10 будинків на користувача (1 вже створено при реєстрації)
        for i in range(9):
            assert client.post("/api/houses", json={"name": f"Дім #{i+2}"}, headers=headers).status_code == 200
        r_quota = client.post("/api/houses", json={"name": "Дім #11 (зайвий)"}, headers=headers)
        assert r_quota.status_code == 400
        assert "10" in r_quota.json()["detail"]

        # 4. Повне каскадне видалення акаунта (DELETE /api/auth/me)
        r_del = client.delete("/api/auth/me", headers=headers)
        assert r_del.status_code == 200
        assert client.get("/api/auth/me", headers=headers).status_code == 401

        # 5. Перевірка Sliding-Window Rate Limiter (HTTP 429 при перевищенні ліміту спроб входу)
        rate_limiter.clear()
        rl_headers = {"X-Test-Rate-Limit": "1", "X-Forwarded-For": "203.0.113.99"}
        statuses = [
            client.post("/api/auth/login", json={"username": "nobody", "password": "bad"}, headers=rl_headers).status_code
            for _ in range(16)
        ]
        assert statuses[:15] == [401] * 15
        assert statuses[15] == 429
        rate_limiter.clear()




