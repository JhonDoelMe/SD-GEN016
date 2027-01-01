import datetime
import json
import logging
import math
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Optional, List, Dict, Any
from zoneinfo import ZoneInfo
from fastapi import HTTPException, status
from sqlalchemy import select, func, or_, and_, update, delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload, raiseload
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.fuel import FuelStock, FuelReceipt, FuelTransfer, utc_now
from backend.app.models.canister import CanisterPool

logger = logging.getLogger("fuel_service")
from backend.app.models.generator import Generator, GeneratorRun
from backend.app.models.facility import Facility
from backend.app.models.audit import AuditLog
from backend.app.schemas.fuel import (
    FuelStockCreate, FuelStockUpdate, FuelReceiptCreate, FuelTransferCreate, FuelBalancesSummary
)
from backend.app.services.audit_service import log_audit

_UA_MONTHS = (
    "", "Січень", "Лютий", "Березень", "Квітень", "Травень", "Червень",
    "Липень", "Серпень", "Вересень", "Жовтень", "Листопад", "Грудень"
)


def to_decimal(val, places: int = 2) -> Decimal:
    """Конвертує значення в Decimal із заданою кількістю знаків та банківським/арифметичним округленням"""
    if val is None:
        return Decimal("0").quantize(Decimal(f"0.{'0' * places}"))
    try:
        if isinstance(val, Decimal):
            d = val
        elif isinstance(val, (int, str)):
            d = Decimal(str(val))
        else:
            fval = float(val)
            if not math.isfinite(fval):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Некоректне числове значення (NaN або Infinity недопустимі).",
                )
            d = Decimal(str(round(fval, places + 2)))
        if not d.is_finite():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Некоректне числове значення (NaN або Infinity недопустимі).",
            )
        return d.quantize(Decimal(f"0.{'0' * places}"), rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Некоректне числове значення.",
        ) from exc


def to_money(val) -> Decimal:
    """Точність для грошових розрахунків: 2 знаки після коми (грн, коп)"""
    return to_decimal(val, 2)


def to_liters(val) -> Decimal:
    """Точність для обліку об'єму пального: 3 знаки після коми (мл)"""
    return to_decimal(val, 3)


def to_float(val, places: int = 2) -> float:
    if val is None:
        return 0.0
    return float(round(float(val), places))


def normalize_fuel_family(fuel_type: Optional[str]) -> str:
    """
    Нормалізує назву або бренд палива до базової родини палив:
    - Бензин 95 / 100: "a95"
    - Дизель / ДП: "dp"
    - Бензин 92: "a92"
    - Газ / LPG / СПБТ: "gas"
    """
    if not fuel_type:
        return ""
    f = fuel_type.strip().lower()
    # Дизель / ДП
    if any(k in f for k in ("дизель", "дп", "dp", "dt", "дт", "diesel")):
        return "dp"
    # Бензин 95 / 100
    if any(k in f for k in ("95", "а-95", "a-95", "100", "pulls", "mustang", "бензин")):
        return "a95"
    # Бензин 92
    if any(k in f for k in ("92", "а-92", "a-92")):
        return "a92"
    # Газ
    if any(k in f for k in ("газ", "lpg", "спбт", "gas", "автогаз")):
        return "gas"
    return f


async def get_or_create_default_stock(db: AsyncSession, facility_id: Optional[int] = None) -> FuelStock:
    """
    FUEL-01: Отримати або створити стандартний склад ПММ для вказаного об'єкта.
    Суворо ізольовано:
    - Заборонено повертати склад іншого об'єкта.
    - Заборонено неявний fallback на facility_id=1.
    - Перевіряється існування об'єкта перед створенням складу.
    """
    if facility_id is not None:
        fac = await db.get(Facility, facility_id)
        if not fac:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Об'єкт з ID {facility_id} не знайдено"
            )

        # Пошук активного складу суворо в межах цього об'єкта
        query = (
            select(FuelStock)
            .options(selectinload(FuelStock.facility))
            .where(FuelStock.facility_id == facility_id, FuelStock.is_active == True)
            .order_by(FuelStock.id.asc())
        )
        res = await db.execute(query)
        stock = res.scalars().first()

        if not stock:
            # Створюємо стандартний склад виключно для цього об'єкта
            stock = FuelStock(
                facility_id=facility_id,
                name="Основний склад ПММ",
                fuel_type="А-95",
                current_balance_l=Decimal("0.000"),
                is_active=True
            )
            db.add(stock)
            try:
                await db.flush()
            except Exception:
                await db.rollback()
                # Захист від race condition при паралельному створенні
                res_retry = await db.execute(query)
                stock = res_retry.scalars().first()
                if not stock:
                    raise
            else:
                await db.commit()
                res_fetch = await db.execute(
                    select(FuelStock).options(selectinload(FuelStock.facility)).where(FuelStock.id == stock.id)
                )
                stock = res_fetch.scalars().first()
        return stock
    else:
        # facility_id is None: адміністративний глобальний контекст
        res_any = await db.execute(
            select(FuelStock)
            .options(selectinload(FuelStock.facility))
            .where(FuelStock.is_active == True)
            .order_by(FuelStock.id.asc())
        )
        stock = res_any.scalars().first()
        if not stock:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="У системі відсутні активні склади ПММ. Вкажіть facility_id для створення складу."
            )
        return stock


async def list_fuel_stocks(
    db: AsyncSession,
    facility_id: Optional[int] = None,
    include_archived: bool = False
) -> List[FuelStock]:
    """Список складів ПММ із фільтрацією за об'єктом та архівацією"""
    query = select(FuelStock).options(selectinload(FuelStock.facility))
    if not include_archived:
        query = query.where(FuelStock.is_active == True)

    if facility_id is not None:
        fac = await db.get(Facility, facility_id)
        if not fac:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Об'єкт з ID {facility_id} не знайдено"
            )
        query = query.where(FuelStock.facility_id == facility_id)

    res = await db.execute(query.order_by(FuelStock.id.asc()))
    stocks = res.scalars().all()

    if not stocks and facility_id is not None:
        # Забезпечуємо хоча б один активний склад для об'єкта
        def_stock = await get_or_create_default_stock(db, facility_id=facility_id)
        return [def_stock]
    return stocks


async def create_fuel_stock(
    db: AsyncSession,
    data: FuelStockCreate,
    user_id: int,
    ip_address: Optional[str] = None
) -> FuelStock:
    """Створити новий склад ПММ для об'єкта"""
    fac = await db.get(Facility, data.facility_id)
    if not fac:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Об'єкт з ID {data.facility_id} не знайдено")

    from backend.app.services.measurement_service import ensure_facility_not_locked_by_measurement
    await ensure_facility_not_locked_by_measurement(db, data.facility_id, "fuel_adjustment")

    initial_bal = to_liters(data.initial_balance_l)
    stock = FuelStock(
        facility_id=data.facility_id,
        name=data.name.strip(),
        fuel_type=data.fuel_type.strip(),
        current_balance_l=initial_bal,
        is_active=True
    )
    db.add(stock)
    await db.flush()

    await log_audit(
        db=db,
        action="FUEL_STOCK_CREATED",
        entity_type="FuelStock",
        entity_id=str(stock.id),
        user_id=user_id,
        details={
            "name": stock.name,
            "facility_id": stock.facility_id,
            "fuel_type": stock.fuel_type,
            "initial_balance_l": float(stock.current_balance_l)
        },
        ip_address=ip_address
    )
    await db.commit()

    res = await db.execute(
        select(FuelStock).options(selectinload(FuelStock.facility)).where(FuelStock.id == stock.id)
    )
    return res.scalars().first()


async def update_fuel_stock(
    db: AsyncSession,
    stock_id: int,
    data: FuelStockUpdate,
    user_id: int,
    ip_address: Optional[str] = None
) -> FuelStock:
    """Оновити параметри складу ПММ (назву, тип палива, об'єкт, статус активності)"""
    stock = (
        await db.execute(select(FuelStock).where(FuelStock.id == stock_id).with_for_update())
    ).scalars().first()
    if not stock:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Склад ПММ не знайдено")

    from backend.app.services.measurement_service import ensure_facility_not_locked_by_measurement
    await ensure_facility_not_locked_by_measurement(db, stock.facility_id, "fuel_adjustment")

    old_details = {
        "name": stock.name,
        "fuel_type": stock.fuel_type,
        "facility_id": stock.facility_id,
        "is_active": stock.is_active
    }

    if data.name is not None and data.name.strip():
        stock.name = data.name.strip()

    if data.fuel_type is not None and data.fuel_type.strip():
        # Перевірка: якщо є залишок, змінювати базову родину пального заборонено без обнулення
        if to_liters(stock.current_balance_l) > Decimal("0.000") and normalize_fuel_family(data.fuel_type) != normalize_fuel_family(stock.fuel_type):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Неможливо змінити тип палива складу з '{stock.fuel_type}' на '{data.fuel_type.strip()}', оскільки на складі є залишок {float(stock.current_balance_l):.1f} л."
            )
        stock.fuel_type = data.fuel_type.strip()
        await db.execute(
            update(CanisterPool)
            .where(CanisterPool.stock_id == stock.id)
            .values(fuel_type=stock.fuel_type)
        )

    if data.facility_id is not None and data.facility_id != stock.facility_id:
        fac = await db.get(Facility, data.facility_id)
        if not fac:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Цільовий об'єкт не знайдено")
        # Забороняємо переносити склад з історією, пулами каністр або залишком на інший об'єкт
        if to_liters(stock.current_balance_l) > Decimal("0.000"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Неможливо змінити об'єкт складу з ненульовим залишком. Перенесіть залишок або створіть новий склад."
            )
        linked_pools = await db.scalar(
            select(func.count(CanisterPool.id)).where(CanisterPool.stock_id == stock.id)
        ) or 0
        linked_receipts = await db.scalar(
            select(func.count(FuelReceipt.id)).where(FuelReceipt.stock_id == stock.id)
        ) or 0
        linked_transfers = await db.scalar(
            select(func.count(FuelTransfer.id)).where(FuelTransfer.stock_id == stock.id)
        ) or 0
        if linked_pools > 0 or linked_receipts > 0 or linked_transfers > 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Неможливо змінити об'єкт складу, який має прив'язані пули каністр або історію операцій."
            )
        stock.facility_id = data.facility_id

    if data.is_active is not None:
        if not data.is_active:
            # Деактивація (архівація) вимагає перевірки залишку
            if to_liters(stock.current_balance_l) > Decimal("0.000"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Неможливо архівувати склад із залишком {float(stock.current_balance_l):.1f} л."
                )
            active_count = await db.scalar(
                select(func.count(FuelStock.id)).where(
                    FuelStock.facility_id == stock.facility_id,
                    FuelStock.is_active == True,
                    FuelStock.id != stock_id
                )
            )
            if (active_count or 0) < 1:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Неможливо архівувати єдиний активний склад на цьому об'єкті."
                )
        stock.is_active = data.is_active

    stock.updated_at = utc_now()
    await db.flush()

    await log_audit(
        db=db,
        action="FUEL_STOCK_UPDATED",
        entity_type="FuelStock",
        entity_id=str(stock.id),
        user_id=user_id,
        details={
            "old": old_details,
            "new": {
                "name": stock.name,
                "fuel_type": stock.fuel_type,
                "facility_id": stock.facility_id,
                "is_active": stock.is_active
            }
        },
        ip_address=ip_address
    )
    await db.commit()

    res = await db.execute(
        select(FuelStock).options(selectinload(FuelStock.facility)).where(FuelStock.id == stock.id)
    )
    return res.scalars().first()


async def delete_fuel_stock(
    db: AsyncSession,
    stock_id: int,
    user_id: int,
    ip_address: Optional[str] = None
) -> dict:
    """
    FUEL-03: Безпечне видалення та архівація складу ПММ.
    - Перевіряє наявність альтернативного активного складу на об'єкті.
    - Якщо склад має залишок — безпечно переносить його на альтернативний склад.
    - Якщо склад має історичні чеки/переміщення — виконується м'яка архівація (is_active=False).
    - Історичні записи НЕ переприв'язуються на інший склад і суворо зберігають автентичний stock_id!
    - Якщо склад порожній і без історії — виконується фізичне видалення.
    """
    stock_meta = (
        await db.execute(select(FuelStock.id, FuelStock.facility_id).where(FuelStock.id == stock_id))
    ).first()
    if not stock_meta:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Склад ПММ не знайдено")

    # Lock all active stocks of the facility in deterministic ID order to serialize concurrent deletions (no deadlock)
    locked_stocks = list(
        (
            await db.execute(
                select(FuelStock)
                .where(
                    or_(
                        FuelStock.id == stock_id,
                        and_(FuelStock.facility_id == stock_meta.facility_id, FuelStock.is_active == True),  # noqa: E712
                    )
                )
                .order_by(FuelStock.id.asc())
                .with_for_update()
            )
        ).scalars().all()
    )
    stock = next((s for s in locked_stocks if int(s.id) == int(stock_id)), None)
    if not stock:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Склад ПММ не знайдено")
    if not stock.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Склад '{stock.name}' вже архівовано."
        )

    from backend.app.services.measurement_service import ensure_facility_not_locked_by_measurement
    await ensure_facility_not_locked_by_measurement(db, stock.facility_id, "fuel_adjustment")

    # Знаходимо альтернативний активний склад цього ж об'єкта
    other_active = [s for s in locked_stocks if int(s.id) != int(stock_id) and s.is_active]
    if not other_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Неможливо видалити єдиний склад ПММ на цьому об'єкті. Створіть інший склад перед видаленням."
        )

    stock_name = stock.name
    fac_id = stock.facility_id
    stock_balance = to_liters(stock.current_balance_l)

    if stock_balance > Decimal("0.000"):
        stock_family = normalize_fuel_family(stock.fuel_type)
        alt_stock = next(
            (s for s in other_active if normalize_fuel_family(s.fuel_type) == stock_family),
            None,
        )
        if not alt_stock:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Неможливо перенести залишок {float(stock_balance):.1f} л типу '{stock.fuel_type}': "
                    f"на об'єкті відсутній інший активний склад із сумісним типом пального."
                ),
            )
    else:
        alt_stock = other_active[0]

    active_pools_count = await db.scalar(
        select(func.count(CanisterPool.id)).where(
            CanisterPool.stock_id == stock_id,
            CanisterPool.is_active == True,  # noqa: E712
        )
    )
    if (active_pools_count or 0) > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Спочатку видаліть або перенесіть активні пули каністр, прив'язані до цього складу ПММ."
        )

    # Перевіряємо наявність історичних операцій (вкл. неактивні пули каністр та їх транзакції)
    any_pools_count = await db.scalar(
        select(func.count(CanisterPool.id)).where(CanisterPool.stock_id == stock_id)
    )
    receipts_count = await db.scalar(
        select(func.count(FuelReceipt.id)).where(FuelReceipt.stock_id == stock_id)
    )
    transfers_count = await db.scalar(
        select(func.count(FuelTransfer.id)).where(FuelTransfer.stock_id == stock_id)
    )
    has_history = ((receipts_count or 0) > 0) or ((transfers_count or 0) > 0) or ((any_pools_count or 0) > 0)

    # Якщо на складі був залишок — переносимо його на альтернативний склад об'єкта (та синхронізуємо його пули каністр)
    if stock_balance > Decimal("0.000"):
        new_alt_bal = to_liters(alt_stock.current_balance_l) + stock_balance
        alt_pools_count = await db.scalar(
            select(func.count(CanisterPool.id)).where(
                CanisterPool.stock_id == alt_stock.id,
                CanisterPool.is_active == True,  # noqa: E712
            )
        ) or 0
        if alt_pools_count > 0:
            from backend.app.services.canister_service import adjust_stock_canisters_to_balance
            await adjust_stock_canisters_to_balance(
                db=db,
                stock=alt_stock,
                target_balance=new_alt_bal,
                user_id=user_id,
                reason=f"Перенесення залишку при видаленні складу '{stock_name}'",
                operation="STOCK_MERGE_TRANSFER",
                comment_prefix=f"Перенесення зі складу '{stock_name}'",
            )
        else:
            alt_stock.current_balance_l = new_alt_bal
            alt_stock.updated_at = utc_now()
        stock.current_balance_l = Decimal("0.000")

    if has_history:
        # М'яка архівація — суворо зберігаємо історію без зміни зовнішніх ключів
        stock.is_active = False
        stock.updated_at = utc_now()
        await db.flush()

        await log_audit(
            db=db,
            action="FUEL_STOCK_DELETED",
            entity_type="FuelStock",
            entity_id=str(stock_id),
            user_id=user_id,
            details={
                "deleted_stock_name": stock_name,
                "transferred_balance_l": float(stock_balance),
                "target_stock_id": alt_stock.id,
                "target_stock_name": alt_stock.name,
                "receipts_count": receipts_count,
                "transfers_count": transfers_count,
                "archived": True
            },
            ip_address=ip_address
        )
    else:
        # Порожній склад без історії видаляється фізично
        await db.delete(stock)
        await db.flush()

        await log_audit(
            db=db,
            action="FUEL_STOCK_DELETED",
            entity_type="FuelStock",
            entity_id=str(stock_id),
            user_id=user_id,
            details={
                "deleted_stock_name": stock_name,
                "transferred_balance_l": float(stock_balance),
                "target_stock_id": alt_stock.id,
                "target_stock_name": alt_stock.name,
                "archived": False
            },
            ip_address=ip_address
        )

    await db.commit()

    detail_msg = f"Склад '{stock_name}' успішно видалено"
    if stock_balance > Decimal("0.000"):
        detail_msg += f". Залишок {float(stock_balance):.1f} л перенесено на склад '{alt_stock.name}'"

    return {
        "ok": True,
        "detail": detail_msg
    }


async def add_fuel_receipt(
    db: AsyncSession,
    receipt_data: FuelReceiptCreate,
    user_id: int,
    ip_address: Optional[str] = None,
    user_permissions: Optional[List[str]] = None,
    is_admin: bool = False,
    _skip_canister_sync: bool = False,
    _auto_commit: bool = True,
) -> FuelReceipt:
    """
    FUEL-02, FUEL-04, FUEL-05, FUEL-06, FUEL-07, FUEL-08:
    Оприбуткування палива з транзакційним блокуванням, перевіркою відповідності об'єкта,
    контролем типу палива, перевіркою дозволу force_confirm та точною арифметикою Decimal.
    """
    # Захист від повторного виконання (Idempotency) із перевіркою належності до об'єкта/складу
    if receipt_data.idempotency_key:
        existing_receipt = (await db.execute(
            select(FuelReceipt)
            .options(selectinload(FuelReceipt.user))
            .where(FuelReceipt.idempotency_key == receipt_data.idempotency_key)
        )).scalars().first()
        if existing_receipt:
            if receipt_data.facility_id is not None and existing_receipt.facility_id is not None and int(existing_receipt.facility_id) != int(receipt_data.facility_id):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ключ ідемпотентності вже використано іншим об'єктом.",
                )
            if receipt_data.stock_id is not None and int(existing_receipt.stock_id) != int(receipt_data.stock_id):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ключ ідемпотентності вже використано для іншого складу ПММ.",
                )
            return existing_receipt

    # Отримуємо склад із блокуванням рядка для запобігання гонкам
    if receipt_data.stock_id:
        res_stock = await db.execute(
            select(FuelStock).where(FuelStock.id == receipt_data.stock_id).with_for_update()
        )
        stock = res_stock.scalars().first()
        if not stock:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Склад ПММ не знайдено")
    else:
        target_facility_id = receipt_data.facility_id or 1
        stock_init = await get_or_create_default_stock(db, facility_id=target_facility_id)
        res_stock = await db.execute(
            select(FuelStock).where(FuelStock.id == stock_init.id).with_for_update()
        )
        stock = res_stock.scalars().first()

    # Перевірка активності складу
    if not stock.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Склад '{stock.name}' архівовано. Оприбуткування палива на архівований склад заборонено."
        )

    # FUEL-04: Сувора валідація facility_id
    effective_facility_id = stock.facility_id
    if receipt_data.facility_id is not None and int(receipt_data.facility_id) != int(effective_facility_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Невідповідність об'єкта: переданий facility_id ({receipt_data.facility_id}) не збігається з об'єктом складу ({effective_facility_id})."
        )

    from backend.app.services.measurement_service import ensure_facility_not_locked_by_measurement
    await ensure_facility_not_locked_by_measurement(db, effective_facility_id, "fuel_receipt")

    # Валідація кількості літрів
    liters = to_liters(receipt_data.liters)
    if liters <= Decimal("0.000"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Кількість літрів має бути більше 0")

    # FUEL-07: Контроль типу пального
    effective_fuel_type = (receipt_data.fuel_type or stock.fuel_type or "А-95").strip()
    stock_current_bal = to_liters(stock.current_balance_l)
    rec_family = normalize_fuel_family(receipt_data.fuel_type)
    stock_family = normalize_fuel_family(stock.fuel_type)

    if stock_current_bal == Decimal("0.000"):
        # Якщо склад порожній (початковий стан), він може прийняти новий тип пального
        if not stock.fuel_type or (rec_family and rec_family != stock_family):
            stock.fuel_type = effective_fuel_type
    elif rec_family and stock_family and rec_family != stock_family:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Невідповідність типу палива: чек містить '{receipt_data.fuel_type}', а склад '{stock.name}' містить залишок типу '{stock.fuel_type}'."
        )

    # FUEL-06: Визначення постачальника за ієрархією
    receipt_provider = (receipt_data.fuel_provider or "").strip().lower()
    if not receipt_provider:
        fac = await db.get(Facility, effective_facility_id)
        if fac and getattr(fac, "default_fuel_provider", None):
            receipt_provider = fac.default_fuel_provider.strip().lower()
        else:
            from backend.app.services.settings_service import get_runtime_setting
            receipt_provider = str(get_runtime_setting("fuel_default_provider", "wog")).strip().lower()
    if receipt_provider not in ("wog", "okko", "other"):
        receipt_provider = "wog"

    # FUEL-08: Розрахунок вартості через точну арифметику Decimal
    price_source = "manual_total"
    if receipt_data.cost_total is not None and receipt_data.cost_total > 0:
        cost_total = to_money(receipt_data.cost_total)
        price_per_l = (cost_total / liters).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        price_source = "manual_total"
    elif receipt_data.price_per_liter is not None and receipt_data.price_per_liter > 0:
        price_per_l = to_money(receipt_data.price_per_liter)
        cost_total = (liters * price_per_l).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        price_source = "manual_unit_price"
    else:
        from backend.app.services.settings_service import resolve_fuel_price_per_liter
        price_resolved, price_source = await resolve_fuel_price_per_liter(
            db, effective_fuel_type, provider=receipt_provider
        )
        price_per_l = to_money(price_resolved)
        cost_total = (liters * price_per_l).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # FUEL-05: Запобіжники значного об'єму та аномальної ціни
    from backend.app.services.settings_service import get_runtime_setting
    max_liters_warn = to_liters(get_runtime_setting("fuel_receipt_max_liters_warning", 1000.0))
    min_price_warn = to_money(get_runtime_setting("fuel_receipt_min_price", 15.0))
    max_price_warn = to_money(get_runtime_setting("fuel_receipt_max_price", 250.0))

    is_volume_breach = liters > max_liters_warn
    is_price_breach = price_per_l < min_price_warn or price_per_l > max_price_warn
    is_safeguard_triggered = is_volume_breach or is_price_breach

    if is_safeguard_triggered:
        if not receipt_data.force_confirm:
            if is_volume_breach:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Запобіжник об'єму палива: вказано значний об'єм ({float(liters):.1f} л > {float(max_liters_warn):.0f} л). "
                        f"Перевірте введені дані (можлива помилка вводу) або підтвердіть дію."
                    )
                )
            else:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Запобіжник вартості палива: розрахункова ціна ({float(price_per_l):.2f} грн/л) виходить за межі "
                        f"очікуваного діапазону ({float(min_price_warn):.0f} - {float(max_price_warn):.0f} грн/л). "
                        f"Перевірте суму чека або підтвердіть дію."
                    )
                )
        else:
            # force_confirm передано: сувора серверна перевірка дозволу
            has_override_permission = is_admin or (
                user_permissions is not None and "fuel:receipt:override" in user_permissions
            )
            if not has_override_permission:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Для підтвердження нетипового об'єму або ціни палива (force_confirm) потрібен дозвіл 'fuel:receipt:override'."
                )

    comment_text = receipt_data.comment
    if price_source in ("system_settings", "internet", "internet_okko"):
        if price_source == "system_settings":
            src_ua = "Налаштування системи"
        elif price_source == "internet_okko":
            src_ua = "АЗК OKKO (авторозрахунок)"
        else:
            src_ua = "АЗК WOG (авторозрахунок)"
        auto_note = f"[Авторозрахунок: {float(price_per_l):.2f} грн/л ({src_ua})]"
        comment_text = f"{comment_text} {auto_note}".strip() if comment_text else auto_note

    receipt = FuelReceipt(
        facility_id=effective_facility_id,
        stock_id=stock.id,
        user_id=user_id,
        fuel_provider=receipt_provider,
        fuel_type=effective_fuel_type,
        liters=liters,
        cost_total=cost_total,
        price_per_liter=price_per_l,
        driver_name=receipt_data.driver_name.strip(),
        receipt_number=receipt_data.receipt_number.strip(),
        comment=comment_text,
        idempotency_key=receipt_data.idempotency_key
    )
    db.add(receipt)

    stock_before = to_liters(stock.current_balance_l)
    stock_after = stock_before + liters
    stock.current_balance_l = stock_after
    stock.updated_at = utc_now()

    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if receipt_data.idempotency_key:
            ex_retry = (
                await db.execute(
                    select(FuelReceipt)
                    .options(selectinload(FuelReceipt.user))
                    .where(FuelReceipt.idempotency_key == receipt_data.idempotency_key)
                )
            ).scalars().first()
            if ex_retry:
                if receipt_data.facility_id is not None and ex_retry.facility_id is not None and int(ex_retry.facility_id) != int(receipt_data.facility_id):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Ключ ідемпотентності вже використано іншим об'єктом.",
                    ) from exc
                if receipt_data.stock_id is not None and int(ex_retry.stock_id) != int(receipt_data.stock_id):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Ключ ідемпотентності вже використано для іншого складу ПММ.",
                    ) from exc
                return ex_retry
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Конфлікт при збереженні надходження ПММ. Спробуйте повторити запит.",
        ) from exc

    if not _skip_canister_sync:
        from backend.app.services.canister_service import apply_direct_receipt_to_canister_pool
        await apply_direct_receipt_to_canister_pool(
            db=db,
            stock=stock,
            liters=liters,
            user_id=user_id,
            receipt_id=receipt.id,
            canister_pool_id=getattr(receipt_data, "canister_pool_id", None),
        )
        stock_after = to_liters(stock.current_balance_l)

    await log_audit(
        db=db,
        action="FUEL_RECEIPT",
        entity_type="FuelStock",
        entity_id=str(stock.id),
        user_id=user_id,
        details={
            "receipt_id": receipt.id,
            "facility_id": effective_facility_id,
            "stock_id": stock.id,
            "stock_name": stock.name,
            "fuel_provider": receipt_provider,
            "liters": float(receipt.liters),
            "cost_total": float(receipt.cost_total),
            "price_per_l": float(price_per_l),
            "price_source": price_source,
            "stock_before": float(stock_before),
            "stock_after": float(stock_after),
            "receipt_no": receipt.receipt_number,
            "driver": receipt.driver_name,
            "is_override": bool(receipt_data.force_confirm),
            "idempotency_key": receipt_data.idempotency_key
        },
        ip_address=ip_address
    )
    if _auto_commit:
        await db.commit()
    return receipt


FUEL_RECEIPT_EDIT_WINDOW_HOURS = 72


async def update_fuel_receipt(
    db: AsyncSession,
    receipt_id: int,
    update_data,
    user_id: int,
    ip_address: Optional[str] = None,
    user_permissions: Optional[List[str]] = None,
    is_admin: bool = False,
) -> FuelReceipt:
    """
    Редагування надходження ПММ на склад (тільки Admin / SuperAdmin) у межах 72 годин від створення.
    При зміні кількості літрів транзакційно перераховує залишок складу та автосинхронізує
    пов'язані пули каністр (Варіант 1) із захистом від від'ємного залишку та переповнення пулу.
    """
    import datetime as _dt

    rec_res = await db.execute(
        select(FuelReceipt)
        .options(selectinload(FuelReceipt.user), selectinload(FuelReceipt.stock).selectinload(FuelStock.facility))
        .where(FuelReceipt.id == receipt_id)
        .with_for_update()
    )
    receipt = rec_res.scalars().first()
    if not receipt:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Надходження ПММ з ID {receipt_id} не знайдено"
        )

    now_dt = utc_now()
    age = now_dt - receipt.created_at
    if age > _dt.timedelta(hours=FUEL_RECEIPT_EDIT_WINDOW_HOURS):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Редагування надходження ПММ дозволено лише протягом {FUEL_RECEIPT_EDIT_WINDOW_HOURS} годин з моменту створення."
        )

    stock_res = await db.execute(
        select(FuelStock)
        .options(selectinload(FuelStock.facility))
        .where(FuelStock.id == receipt.stock_id)
        .with_for_update()
    )
    stock = stock_res.scalars().first()
    if not stock:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Пов'язаний склад ПММ не знайдено"
        )

    effective_facility_id = receipt.facility_id or stock.facility_id
    if effective_facility_id:
        from backend.app.services.measurement_service import ensure_facility_not_locked_by_measurement
        await ensure_facility_not_locked_by_measurement(db, effective_facility_id, "fuel_receipt")

    old_liters = to_liters(receipt.liters)
    old_cost_total = to_money(receipt.cost_total)
    old_price_per_l = to_money(receipt.price_per_liter)
    old_provider = (getattr(receipt, "fuel_provider", "wog") or "wog").strip().lower()

    before_snapshot = {
        "fuel_provider": old_provider,
        "liters": float(old_liters),
        "cost_total": float(old_cost_total),
        "price_per_liter": float(old_price_per_l),
        "driver_name": receipt.driver_name,
        "receipt_number": receipt.receipt_number,
        "comment": receipt.comment,
    }

    new_provider = old_provider
    if update_data.fuel_provider is not None:
        cand_prov = update_data.fuel_provider.strip().lower()
        if cand_prov not in ("wog", "okko", "other"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Некоректна мережа АЗС (дозволено: wog, okko, other)"
            )
        new_provider = cand_prov

    new_liters = to_liters(update_data.liters) if update_data.liters is not None else old_liters
    if new_liters <= Decimal("0.000"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Кількість літрів повинна бути більшою за 0"
        )

    if update_data.cost_total is not None and update_data.cost_total > 0:
        new_cost_total = to_money(update_data.cost_total)
        new_price_per_l = (new_cost_total / new_liters).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    elif update_data.price_per_liter is not None and update_data.price_per_liter > 0:
        new_price_per_l = to_money(update_data.price_per_liter)
        new_cost_total = (new_liters * new_price_per_l).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    elif new_liters != old_liters:
        new_price_per_l = old_price_per_l
        new_cost_total = (new_liters * new_price_per_l).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    else:
        new_cost_total = old_cost_total
        new_price_per_l = old_price_per_l

    # Перевірка запобіжників об'єму та вартості (аналогічно add_fuel_receipt)
    from backend.app.services.settings_service import get_runtime_setting
    max_liters_warn = to_liters(get_runtime_setting("fuel_receipt_max_liters_warning", 1000.0))
    min_price_warn = to_money(get_runtime_setting("fuel_receipt_min_price", 15.0))
    max_price_warn = to_money(get_runtime_setting("fuel_receipt_max_price", 250.0))

    is_volume_breach = new_liters > max_liters_warn
    is_price_breach = new_price_per_l < min_price_warn or new_price_per_l > max_price_warn
    if is_volume_breach or is_price_breach:
        if not update_data.force_confirm:
            if is_volume_breach:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Запобіжник об'єму палива: вказано значний об'єм ({float(new_liters):.1f} л > {float(max_liters_warn):.0f} л). "
                        f"Перевірте введені дані або підтвердіть дію."
                    )
                )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Запобіжник вартості палива: розрахункова ціна ({float(new_price_per_l):.2f} грн/л) виходить за межі "
                    f"очікуваного діапазону ({float(min_price_warn):.0f} - {float(max_price_warn):.0f} грн/л). "
                    f"Перевірте суму чека або підтвердіть дію."
                )
            )
        has_override_permission = is_admin or (
            user_permissions is not None and "fuel:receipt:override" in user_permissions
        )
        if not has_override_permission:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Для підтвердження нетипового об'єму або ціни палива (force_confirm) потрібен дозвіл 'fuel:receipt:override'."
            )

    delta_liters = new_liters - old_liters
    stock_before = to_liters(stock.current_balance_l)
    stock_after = stock_before + delta_liters
    reason_clean = update_data.edit_reason.strip()

    if delta_liters != Decimal("0.000"):
        if stock_after < Decimal("0.000"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Неможливо зменшити надходження на {float(abs(delta_liters)):.1f} л: "
                    f"поточний залишок складу ПММ ({float(stock_before):.1f} л) стане від'ємним "
                    f"(частину палива вже витрачено)."
                )
            )

        from backend.app.models.canister import CanisterPool
        from backend.app.services.canister_service import (
            adjust_stock_canisters_to_balance,
            compute_stock_canister_breakdown,
        )

        pools = list(
            (
                await db.execute(
                    select(CanisterPool)
                    .where(CanisterPool.stock_id == stock.id, CanisterPool.is_active == True)  # noqa: E712
                    .order_by(CanisterPool.id.asc())
                    .with_for_update()
                )
            ).scalars().all()
        )
        if pools:
            _, max_capacity = compute_stock_canister_breakdown(pools, stock_after)
            if stock_after > max_capacity:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Неможливо збільшити надходження на {float(delta_liters):.1f} л: "
                        f"новий залишок складу ({float(stock_after):.1f} л) перевищує сумарну місткість "
                        f"прив'язаного пулу каністр ({float(max_capacity):.1f} л)."
                    )
                )
            await adjust_stock_canisters_to_balance(
                db=db,
                stock=stock,
                target_balance=stock_after,
                user_id=user_id,
                reason=reason_clean,
                operation="RECEIPT_EDIT",
                comment_prefix=f"Правка надходження #{receipt.id}",
            )
            stock_after = to_liters(stock.current_balance_l)
        else:
            stock.current_balance_l = stock_after
            stock.updated_at = now_dt

    receipt.fuel_provider = new_provider
    receipt.liters = new_liters
    receipt.cost_total = new_cost_total
    receipt.price_per_liter = new_price_per_l
    if update_data.driver_name is not None:
        receipt.driver_name = update_data.driver_name.strip()
    if update_data.receipt_number is not None:
        receipt.receipt_number = update_data.receipt_number.strip()
    if update_data.comment is not None:
        receipt.comment = update_data.comment.strip() or None

    after_snapshot = {
        "fuel_provider": receipt.fuel_provider,
        "liters": float(receipt.liters),
        "cost_total": float(receipt.cost_total),
        "price_per_liter": float(receipt.price_per_liter),
        "driver_name": receipt.driver_name,
        "receipt_number": receipt.receipt_number,
        "comment": receipt.comment,
    }

    await log_audit(
        db=db,
        action="FUEL_RECEIPT_UPDATED",
        entity_type="FuelReceipt",
        entity_id=str(receipt.id),
        user_id=user_id,
        details={
            "receipt_id": receipt.id,
            "facility_id": effective_facility_id,
            "stock_id": stock.id,
            "stock_name": stock.name,
            "delta_liters": float(delta_liters),
            "stock_before": float(stock_before),
            "stock_after": float(stock_after),
            "reason": reason_clean,
            "before": before_snapshot,
            "after": after_snapshot,
            "is_override": bool(update_data.force_confirm),
        },
        ip_address=ip_address,
    )

    await db.commit()
    return receipt


async def transfer_fuel_to_tank(
    db: AsyncSession,
    transfer_data: FuelTransferCreate,
    user_id: int,
    ip_address: Optional[str] = None
) -> FuelTransfer:
    """
    FUEL-02, FUEL-04, FUEL-07, FUEL-08:
    Заправка бака генератора зі складу з транзакційними блокуваннями для виключення race condition,
    контролем належності до об'єкта, сумісності типу палива та захистом від переливу/від'ємного залишку.
    """
    # Захист від повторного виконання запиту із перевіркою належності до об'єкта/складу/генератора
    if transfer_data.idempotency_key:
        existing_tr = (await db.execute(
            select(FuelTransfer)
            .options(selectinload(FuelTransfer.user))
            .where(FuelTransfer.idempotency_key == transfer_data.idempotency_key)
        )).scalars().first()
        if existing_tr:
            if transfer_data.facility_id is not None and existing_tr.facility_id is not None and int(existing_tr.facility_id) != int(transfer_data.facility_id):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ключ ідемпотентності вже використано іншим об'єктом.",
                )
            if transfer_data.stock_id is not None and int(existing_tr.stock_id) != int(transfer_data.stock_id):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ключ ідемпотентності вже використано для іншого складу ПММ.",
                )
            if transfer_data.generator_id is not None and int(existing_tr.generator_id) != int(transfer_data.generator_id):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ключ ідемпотентності вже використано для іншого генератора.",
                )
            return existing_tr

    # Послідовне взяття блокувань: спочатку склад, потім генератор
    if transfer_data.stock_id:
        res_st = await db.execute(
            select(FuelStock).where(FuelStock.id == transfer_data.stock_id).with_for_update()
        )
        stock = res_st.scalars().first()
    else:
        if not transfer_data.facility_id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Вкажіть stock_id або facility_id")
        stock_init = await get_or_create_default_stock(db, facility_id=transfer_data.facility_id)
        res_st = await db.execute(
            select(FuelStock).where(FuelStock.id == stock_init.id).with_for_update()
        )
        stock = res_st.scalars().first()

    if not stock:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Склад ПММ не знайдено")
    if not stock.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Склад '{stock.name}' архівовано. Заправка з архівованого складу неможлива."
        )

    # Отримуємо генератор із блокуванням
    if not transfer_data.generator_id:
        # Якщо генератор не вказано, шукаємо генератор цього об'єкта
        gen_q = select(Generator).options(
            raiseload(Generator.schedules), raiseload(Generator.maintenance_schedules)
        ).where(Generator.facility_id == stock.facility_id).order_by(Generator.id.asc()).with_for_update()
        res_gen = await db.execute(gen_q)
        generator = res_gen.scalars().first()
    else:
        res_gen = await db.execute(
            select(Generator).where(Generator.id == transfer_data.generator_id).with_for_update()
        )
        generator = res_gen.scalars().first()

    if not generator:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Генератор не знайдено")

    # FUEL-04: Ізоляція об'єктів — генератор і склад повинні належати одному об'єкту
    if generator.facility_id and stock.facility_id and int(generator.facility_id) != int(stock.facility_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Неможливо виконати заправку: генератор '{generator.name}' (об'єкт ID {generator.facility_id}) "
                f"та склад ПММ '{stock.name}' (об'єкт ID {stock.facility_id}) належать до різних об'єктів."
            )
        )

    if transfer_data.facility_id is not None and int(transfer_data.facility_id) != int(stock.facility_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Невідповідність об'єкта: переданий facility_id ({transfer_data.facility_id}) не збігається з об'єктом складу ({stock.facility_id})."
        )

    facility_id = stock.facility_id

    if not getattr(generator, "is_active", True) or str(generator.status or "").upper() == "ARCHIVED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Заправка архівованого генератора '{generator.name}' заборонена.",
        )

    if str(generator.status or "").upper() == "RUNNING":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Заправка під час роботи генератора '{generator.name}' заборонена з міркувань безпеки! "
                f"Спочатку зупиніть генератор, щоб зафіксувати витрату пального."
            ),
        )

    from backend.app.services.measurement_service import (
        ensure_facility_not_locked_by_measurement,
        increment_active_measurement_added_fuel,
        is_generator_in_measurement_mode,
    )
    await ensure_facility_not_locked_by_measurement(db, facility_id, "fuel_transfer")
    in_meas = await is_generator_in_measurement_mode(db, generator.id)

    # FUEL-07: Перевірка сумісності типу пального
    st_family = normalize_fuel_family(stock.fuel_type)
    gen_family = normalize_fuel_family(generator.fuel_type)
    if st_family != gen_family:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Несумісність типів палива: генератор '{generator.name}' потребує '{generator.fuel_type}', "
                f"а на складі '{stock.name}' зберігається '{stock.fuel_type}'."
            )
        )

    liters = to_liters(transfer_data.liters)
    if liters <= Decimal("0.000"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Кількість літрів заправки має бути більше 0")

    # FUEL-02: Перевірка достатності залишку на складі (захист від від'ємного залишку)
    src_before = to_liters(stock.current_balance_l)
    if src_before < liters:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Недостатньо палива на складі ПММ! Доступно: {float(src_before):.1f} л, запитано: {float(liters):.1f} л"
        )

    # FUEL-02: Захист від переливу бака генератора (в режимі вимірювання допускаємо долив до фізичної ємності бака;
    # для звичайної заправки до повного враховуємо похибку округлення відображення до 0.05 л)
    tank_before = to_liters(generator.fuel_tank_level_l)
    tank_cap = to_liters(generator.tank_capacity_l)
    tank_after = tank_before + liters
    if tank_after > tank_cap:
        rounding_slack = Decimal("0.050")
        if in_meas and liters <= tank_cap:
            tank_after = tank_cap
        elif tank_before < tank_cap and tank_after <= tank_cap + rounding_slack:
            tank_after = tank_cap
        else:
            max_possible = tank_cap if in_meas else max(Decimal("0.000"), tank_cap - tank_before)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Перевищення місткості бака! Місткість: {float(tank_cap):.1f} л, поточний рівень: {float(tank_before):.1f} л. "
                    f"Можна додати максимум: {float(max_possible):.1f} л"
                )
            )

    src_after = src_before - liters
    stock.current_balance_l = src_after
    stock.updated_at = utc_now()

    generator.fuel_tank_level_l = float(tank_after)
    generator.updated_at = utc_now()

    transfer = FuelTransfer(
        facility_id=facility_id,
        stock_id=stock.id,
        generator_id=generator.id,
        user_id=user_id,
        liters=liters,
        source_balance_before=src_before,
        source_balance_after=src_after,
        tank_balance_before=tank_before,
        tank_balance_after=tank_after,
        comment=transfer_data.comment,
        idempotency_key=transfer_data.idempotency_key
    )
    db.add(transfer)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if transfer_data.idempotency_key:
            ex_tr_retry = (
                await db.execute(
                    select(FuelTransfer)
                    .options(selectinload(FuelTransfer.user))
                    .where(FuelTransfer.idempotency_key == transfer_data.idempotency_key)
                )
            ).scalars().first()
            if ex_tr_retry:
                if transfer_data.facility_id is not None and ex_tr_retry.facility_id is not None and int(ex_tr_retry.facility_id) != int(transfer_data.facility_id):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Ключ ідемпотентності вже використано іншим об'єктом.",
                    ) from exc
                if transfer_data.stock_id is not None and int(ex_tr_retry.stock_id) != int(transfer_data.stock_id):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Ключ ідемпотентності вже використано для іншого складу ПММ.",
                    ) from exc
                if transfer_data.generator_id is not None and int(ex_tr_retry.generator_id) != int(transfer_data.generator_id):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Ключ ідемпотентності вже використано для іншого генератора.",
                    ) from exc
                return ex_tr_retry
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Конфлікт при збереженні заправки генератора. Спробуйте повторити запит.",
        ) from exc

    from backend.app.services.canister_service import consume_from_canister_pool_for_transfer
    canister_breakdown = await consume_from_canister_pool_for_transfer(
        db=db,
        stock=stock,
        liters=liters,
        user_id=user_id,
        transfer_id=transfer.id,
        canister_pool_id=getattr(transfer_data, "canister_pool_id", None),
    )

    await increment_active_measurement_added_fuel(db, generator.id, liters)

    audit_details = {
        "facility_id": facility_id,
        "stock_id": stock.id,
        "generator_id": generator.id,
        "liters": float(transfer.liters),
        "stock_before": float(src_before),
        "stock_after": float(stock.current_balance_l),
        "tank_before": float(tank_before),
        "tank_after": float(tank_after),
        "idempotency_key": transfer_data.idempotency_key,
    }
    if canister_breakdown is not None:
        used_res, opened_cnt, res_after = canister_breakdown
        transfer._used_from_reserve_l = float(used_res)
        transfer._opened_canisters_count = int(opened_cnt)
        transfer._canister_reserve_after_l = float(res_after)
        audit_details.update({
            "used_from_reserve_l": float(used_res),
            "opened_canisters_count": int(opened_cnt),
            "canister_reserve_after_l": float(res_after),
        })
    else:
        transfer._used_from_reserve_l = None
        transfer._opened_canisters_count = None
        transfer._canister_reserve_after_l = None

    await log_audit(
        db=db,
        action="FUEL_TRANSFER_TO_TANK",
        entity_type="FuelTransfer",
        entity_id=str(transfer.id),
        user_id=user_id,
        details=audit_details,
        ip_address=ip_address
    )
    await db.commit()
    return transfer


def compute_generator_live_fuel_l(
    generator: Generator,
    active_run: Optional[GeneratorRun],
    now_dt: Optional[datetime.datetime] = None,
    clamp_zero: bool = False,
) -> float:
    """
    Обчислює живий розрахунковий залишок пального у баку одного генератора.
    Використовує стартовий рівень активного циклу та номінальну витрату за фактичний час.
    """
    base_fuel = float(generator.fuel_tank_level_l or 0.0)
    if (
        str(generator.status or "").upper() != "RUNNING"
        or not active_run
        or not active_run.start_time
    ):
        return round(max(0.0, base_fuel) if clamp_zero else base_fuel, 3)

    ref_now = now_dt or utc_now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=datetime.timezone.utc)
    start_dt = active_run.start_time
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=datetime.timezone.utc)

    elapsed_hours = max(0.0, (ref_now - start_dt).total_seconds() / 3600.0)
    start_fuel = float(
        active_run.start_fuel_level_l
        if active_run.start_fuel_level_l is not None
        else base_fuel
    )
    nominal = float(generator.nominal_consumption_l_per_h or 0.0)
    live_val = start_fuel - (elapsed_hours * nominal)
    if clamp_zero:
        live_val = max(0.0, live_val)
    return round(live_val, 3)


async def compute_live_tank_levels_map(
    db: AsyncSession,
    generators: List[Generator],
) -> Dict[int, float]:
    """
    Розраховує актуальний (live) рівень пального у баку для кожного генератора.
    Для генераторів зі статусом RUNNING віднімає розрахункове споживання від стартового рівня
    активного циклу без передчасної зміни збереженого значення в БД.
    """
    if not generators:
        return {}

    live_map: Dict[int, float] = {
        int(g.id): round(float(g.fuel_tank_level_l or 0.0), 3)
        for g in generators
    }
    running_gens = [g for g in generators if str(g.status or "").upper() == "RUNNING"]
    if not running_gens:
        return live_map

    running_ids = [int(g.id) for g in running_gens]
    run_res = await db.execute(
        select(GeneratorRun)
        .where(
            GeneratorRun.generator_id.in_(running_ids),
            GeneratorRun.status == "RUNNING",
        )
        .order_by(GeneratorRun.id.desc())
    )
    active_runs: Dict[int, GeneratorRun] = {}
    for r in run_res.scalars().all():
        gid = int(r.generator_id)
        if gid not in active_runs:
            active_runs[gid] = r

    now_dt = utc_now()
    for g in running_gens:
        gid = int(g.id)
        run = active_runs.get(gid)
        if not run or not run.start_time:
            continue
        live_map[gid] = compute_generator_live_fuel_l(g, run, now_dt=now_dt, clamp_zero=False)

    return live_map


async def compute_monthly_fuel_analytics(
    db: AsyncSession,
    gens: List[Generator],
    live_map: Dict[int, float],
) -> Dict[str, Any]:
    """
    Обчислює за поточний календарний місяць (Europe/Kyiv):
    1) monthly_deficit_l — накопичений обліковий дефіцит/надлишок з AuditLog (GENERATOR_FUEL_DEFICIT),
       який автоматично скидається 1-го числа кожного місяця і не потрапляє в Excel/PDF звіти.
    2) monthly_burned_fuel_l ("по живому") — реально спалене з бака паливо:
       max(0, бак_на_початок_місяця + заправки_в_бак_за_місяць - поточний_бак).
       Паливо на складі та залишок у баку НЕ входять до чисельника.
    3) monthly_operating_hours — фактично відпрацьовані години за місяць (без тестових пусків).
    4) monthly_avg_consumption_l_per_h — середня фактична витрата (л/год), коли відпрацьовано >= 1.0 год і спалено > 0 л.
    """
    from backend.app.services.settings_service import get_runtime_timezone

    tz = ZoneInfo(get_runtime_timezone())
    now_local = datetime.datetime.now(tz)
    month_start_local = now_local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month_start_naive_utc = month_start_local.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    now_naive_utc = utc_now()
    month_label = f"{_UA_MONTHS[now_local.month]} {now_local.year}"

    gen_ids = [int(g.id) for g in gens if g.id is not None]
    if not gen_ids:
        return {
            "monthly_deficit_l": 0.0,
            "monthly_burned_fuel_l": 0.0,
            "monthly_operating_hours": 0.0,
            "monthly_avg_consumption_l_per_h": None,
            "monthly_period_label": month_label,
        }

    # 1. Monthly deficit from AuditLog (GENERATOR_FUEL_DEFICIT)
    gen_id_strs = [str(gid) for gid in gen_ids]
    deficit_rows = (
        await db.execute(
            select(AuditLog.details_json)
            .where(
                AuditLog.action == "GENERATOR_FUEL_DEFICIT",
                AuditLog.entity_type == "Generator",
                AuditLog.entity_id.in_(gen_id_strs),
                AuditLog.created_at >= month_start_naive_utc,
            )
        )
    ).scalars().all()
    monthly_deficit = 0.0
    for raw_json in deficit_rows:
        if not raw_json:
            continue
        try:
            det = json.loads(raw_json)
            shortage = float(det.get("fuel_shortage_l") or 0.0)
            if shortage > 0:
                monthly_deficit += shortage
        except Exception as exc:
            logger.debug("Skipping malformed fuel deficit JSON row: %s", exc)
            continue

    # 2. Monthly runs (non-test) & transfers for target generators
    runs_month = list(
        (
            await db.execute(
                select(GeneratorRun)
                .where(
                    GeneratorRun.generator_id.in_(gen_ids),
                    GeneratorRun.is_test == False,  # noqa: E712
                    GeneratorRun.status != "TEST",
                    GeneratorRun.start_time >= month_start_naive_utc,
                )
                .order_by(GeneratorRun.start_time.asc(), GeneratorRun.id.asc())
            )
        ).scalars().all()
    )

    transfers_month = list(
        (
            await db.execute(
                select(FuelTransfer)
                .where(
                    FuelTransfer.generator_id.in_(gen_ids),
                    FuelTransfer.created_at >= month_start_naive_utc,
                )
                .order_by(FuelTransfer.created_at.asc(), FuelTransfer.id.asc())
            )
        ).scalars().all()
    )

    runs_by_gen: Dict[int, List[GeneratorRun]] = {gid: [] for gid in gen_ids}
    for r in runs_month:
        runs_by_gen.setdefault(int(r.generator_id), []).append(r)

    tr_by_gen: Dict[int, List[FuelTransfer]] = {gid: [] for gid in gen_ids}
    for t in transfers_month:
        if t.generator_id is not None:
            tr_by_gen.setdefault(int(t.generator_id), []).append(t)

    total_burned = 0.0
    total_hours = 0.0

    for g in gens:
        gid = int(g.id)
        g_runs = runs_by_gen.get(gid, [])
        g_trs = tr_by_gen.get(gid, [])

        for r in g_runs:
            if r.status == "COMPLETED" and r.duration_hours is not None:
                total_hours += max(0.0, float(r.duration_hours))
            elif r.status == "RUNNING" and r.start_time:
                elapsed_h = max(0.0, (now_naive_utc - r.start_time).total_seconds() / 3600.0)
                total_hours += elapsed_h

        cur_tank = max(0.0, float(live_map.get(gid, g.fuel_tank_level_l or 0.0)))
        first_run = g_runs[0] if g_runs else None
        first_tr = g_trs[0] if g_trs else None

        if first_run is None and first_tr is None:
            start_tank = cur_tank
        elif first_run is not None and (first_tr is None or first_run.start_time <= first_tr.created_at):
            start_tank = max(0.0, float(first_run.start_fuel_level_l if first_run.start_fuel_level_l is not None else cur_tank))
        else:
            start_tank = max(0.0, float(first_tr.tank_balance_before if first_tr.tank_balance_before is not None else cur_tank))

        transferred_sum = sum(max(0.0, float(t.liters or 0.0)) for t in g_trs)
        burned_g = max(0.0, start_tank + transferred_sum - cur_tank)
        total_burned += burned_g

    avg_rate: Optional[float] = None
    if total_hours >= 1.0 and total_burned > 0.0:
        avg_rate = round(total_burned / total_hours, 2)

    return {
        "monthly_deficit_l": round(monthly_deficit, 2),
        "monthly_burned_fuel_l": round(total_burned, 2),
        "monthly_operating_hours": round(total_hours, 2),
        "monthly_avg_consumption_l_per_h": avg_rate,
        "monthly_period_label": month_label,
    }


async def get_fuel_balances_summary(
    db: AsyncSession,
    facility_id: Optional[int] = None,
    generator_id: Optional[int] = None
) -> FuelBalancesSummary:
    """
    FUEL-09: Розрахунок зведених залишків пального.
    - Для конкретного об'єкта повертає суму складів цього об'єкта та агрегат усіх його генераторів (без .first()).
    - Для глобального адміністративного запиту підсумовує всі склади та всі генератори системи.
    - Під час активної роботи генератора tank_balance_l відображає живий розрахунковий залишок у баку,
      узгоджений із головним дашбордом.
    - Агрегати надходжень, витрат та середньої ціни розраховуються суворо за обраним масштабом.
    """
    if facility_id is not None:
        # 1. Складські залишки конкретного об'єкта (лише активні склади)
        stock_sum_q = select(func.coalesce(func.sum(FuelStock.current_balance_l), 0.0)).where(
            FuelStock.facility_id == facility_id,
            FuelStock.is_active == True
        )
        warehouse_balance = (await db.execute(stock_sum_q)).scalar_one()

        # 2. Залишки баків генераторів об'єкта (живий розрахунковий + обліковий)
        gen_q = (
            select(Generator)
            .options(raiseload(Generator.schedules), raiseload(Generator.maintenance_schedules))
            .where(Generator.facility_id == facility_id)
        )
        if generator_id:
            gen_q = gen_q.where(Generator.id == generator_id)
        gens = list((await db.execute(gen_q)).scalars().all())
        live_map = await compute_live_tank_levels_map(db, gens)
        tank_balance = sum(live_map.get(int(g.id), float(g.fuel_tank_level_l or 0.0)) for g in gens)
        accounting_balance = sum(float(g.fuel_tank_level_l or 0.0) for g in gens)
        tank_capacity = sum(float(g.tank_capacity_l or 0.0) for g in gens)
        has_running = any(str(g.status or "").upper() == "RUNNING" for g in gens)

        # 3. Агрегат надходжень
        rec_query = select(
            func.coalesce(func.sum(FuelReceipt.liters), 0.0),
            func.coalesce(func.sum(FuelReceipt.cost_total), 0.0)
        ).outerjoin(FuelStock, FuelReceipt.stock_id == FuelStock.id).where(
            or_(FuelReceipt.facility_id == facility_id, FuelStock.facility_id == facility_id)
        )
        total_received_l, total_spent_uah = (await db.execute(rec_query)).first()

        # 4. Агрегат заправок баків
        tr_query = select(func.coalesce(func.sum(FuelTransfer.liters), 0.0))
        if generator_id:
            tr_query = tr_query.where(FuelTransfer.generator_id == generator_id)
        else:
            tr_query = tr_query.where(FuelTransfer.facility_id == facility_id)
        total_transferred_l = (await db.execute(tr_query)).scalar_one()

        # 5. Агрегат розрахункового споживання мотогодинами (без тестових пусків)
        runs_query = select(func.coalesce(func.sum(GeneratorRun.calculated_consumption_l), 0.0)).join(
            Generator, GeneratorRun.generator_id == Generator.id
        ).where(GeneratorRun.is_test == False, GeneratorRun.status != "TEST")
        if generator_id:
            runs_query = runs_query.where(GeneratorRun.generator_id == generator_id)
        else:
            runs_query = runs_query.where(Generator.facility_id == facility_id)
        total_consumed_l = (await db.execute(runs_query)).scalar_one()

    else:
        # Глобальний звіт: сумуємо всі доступні активи
        stock_sum_q = select(func.coalesce(func.sum(FuelStock.current_balance_l), 0.0)).where(
            FuelStock.is_active == True
        )
        warehouse_balance = (await db.execute(stock_sum_q)).scalar_one()

        gen_q = select(Generator).options(
            raiseload(Generator.schedules), raiseload(Generator.maintenance_schedules)
        )
        if generator_id:
            gen_q = gen_q.where(Generator.id == generator_id)
        gens = list((await db.execute(gen_q)).scalars().all())
        live_map = await compute_live_tank_levels_map(db, gens)
        tank_balance = sum(live_map.get(int(g.id), float(g.fuel_tank_level_l or 0.0)) for g in gens)
        accounting_balance = sum(float(g.fuel_tank_level_l or 0.0) for g in gens)
        tank_capacity = sum(float(g.tank_capacity_l or 0.0) for g in gens)
        has_running = any(str(g.status or "").upper() == "RUNNING" for g in gens)

        rec_query = select(
            func.coalesce(func.sum(FuelReceipt.liters), 0.0),
            func.coalesce(func.sum(FuelReceipt.cost_total), 0.0)
        )
        total_received_l, total_spent_uah = (await db.execute(rec_query)).first()

        tr_query = select(func.coalesce(func.sum(FuelTransfer.liters), 0.0))
        if generator_id:
            tr_query = tr_query.where(FuelTransfer.generator_id == generator_id)
        total_transferred_l = (await db.execute(tr_query)).scalar_one()

        runs_query = select(func.coalesce(func.sum(GeneratorRun.calculated_consumption_l), 0.0)).where(
            GeneratorRun.is_test == False, GeneratorRun.status != "TEST"
        )
        if generator_id:
            runs_query = runs_query.where(GeneratorRun.generator_id == generator_id)
        total_consumed_l = (await db.execute(runs_query)).scalar_one()

    avg_price = round(float(total_spent_uah) / float(total_received_l), 2) if float(total_received_l) > 0 else 0.0

    canister_q = select(
        func.coalesce(func.sum(CanisterPool.total_count), 0),
        func.coalesce(func.sum(CanisterPool.full_count), 0),
        func.coalesce(func.sum(CanisterPool.empty_count), 0),
        func.coalesce(func.sum(CanisterPool.away_refill_count), 0),
        func.coalesce(func.sum(CanisterPool.reserve_liters), 0.0),
    ).where(CanisterPool.is_active == True)  # noqa: E712
    if facility_id is not None:
        canister_q = canister_q.where(CanisterPool.facility_id == facility_id)
    c_total, c_full, c_empty, c_away, c_reserve = (await db.execute(canister_q)).first()

    monthly_stats = await compute_monthly_fuel_analytics(db, gens, live_map)

    return FuelBalancesSummary(
        warehouse_balance_l=to_float(warehouse_balance, 3),
        tank_balance_l=to_float(tank_balance, 3),
        tank_accounting_balance_l=to_float(accounting_balance, 3),
        has_running_generators=has_running,
        tank_capacity_l=to_float(tank_capacity, 3),
        total_received_l=to_float(total_received_l, 3),
        total_spent_uah=to_float(total_spent_uah, 2),
        avg_price_per_liter=avg_price,
        total_transferred_l=to_float(total_transferred_l, 3),
        total_calculated_consumed_l=to_float(total_consumed_l, 3),
        canisters_total=int(c_total or 0),
        canisters_full=int(c_full or 0),
        canisters_empty=int(c_empty or 0),
        canisters_away=int(c_away or 0),
        canister_reserve_l=to_float(c_reserve, 3),
        monthly_deficit_l=monthly_stats["monthly_deficit_l"],
        monthly_burned_fuel_l=monthly_stats["monthly_burned_fuel_l"],
        monthly_operating_hours=monthly_stats["monthly_operating_hours"],
        monthly_avg_consumption_l_per_h=monthly_stats["monthly_avg_consumption_l_per_h"],
        monthly_period_label=monthly_stats["monthly_period_label"],
    )


async def validate_and_reconcile_generator_tank_level(
    db: AsyncSession,
    generator: Generator,
    actual_fuel_l: float,
    user_id: Optional[int],
    ip_address: Optional[str] = None,
    context: str = "START",
    reason: Optional[str] = None,
    expected_before_l: Optional[float] = None
) -> float:
    """
    GEN-04, GEN-14: Валідація та звірка фактичного рівня пального в баку генератора
    в межах активної транзакції (без власного commit).
    Забороняє від'ємний залишок (< 0) та перевищення місткості бака (> tank_capacity_l).
    Якщо введений рівень відрізняється від розрахункового/попереднього, створює запис аудиту звірки.
    """
    actual_dec = to_liters(actual_fuel_l)
    cap_dec = to_liters(generator.tank_capacity_l)
    if actual_dec < Decimal("0.000"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Рівень пального в баку не може бути від'ємним ({to_float(actual_dec, 3)} л)."
        )
    if actual_dec > cap_dec:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Вказаний рівень пального ({to_float(actual_dec, 3)} л) перевищує місткість бака генератора ({to_float(cap_dec, 3)} л)."
        )

    prev_dec = to_liters(expected_before_l if expected_before_l is not None else generator.fuel_tank_level_l)
    diff_dec = actual_dec - prev_dec
    new_val_float = to_float(actual_dec, 3)
    generator.fuel_tank_level_l = new_val_float

    if abs(diff_dec) >= Decimal("0.001"):
        await log_audit(
            db=db,
            action="GENERATOR_FUEL_RECONCILED",
            entity_type="Generator",
            entity_id=str(generator.id),
            user_id=user_id,
            details={
                "context": context,
                "facility_id": generator.facility_id,
                "fuel_type": generator.fuel_type,
                "expected_balance_l": str(prev_dec),
                "actual_balance_l": str(actual_dec),
                "difference_l": str(diff_dec),
                "reason": (reason or f"Звірка фактичного рівня пального під час операції {context}")
            },
            ip_address=ip_address
        )
    return new_val_float


async def consume_generator_fuel(
    db: AsyncSession,
    generator: Generator,
    consumed_l: float,
    user_id: Optional[int],
    ip_address: Optional[str] = None,
    run_id: Optional[int] = None,
    actual_end_fuel_l: Optional[float] = None,
    discrepancy_reason: Optional[str] = None,
    allow_system_clamp: bool = True,
    suppress_deficit_audit: bool = False,
) -> dict:
    """
    GEN-04, GEN-14: Єдиний сервісний механізм списання пального з бака генератора
    в межах спільної транзакції (без внутрішнього commit).
    - Забороняє від'ємне споживання (< 0) та перевищення місткості бака (> tank_capacity_l).
    - Якщо розрахунковий залишок іде в мінус (напрацювання на надлишку / пуск із 0 л),
      бак автоматично обнуляється (0.0 л), у звіт іде лише реально списане з бака (`tank_deducted_l`),
      а різниця (`fuel_shortage_l`) фіксується виключно в AuditLog (`GENERATOR_FUEL_DEFICIT`) та у вікні дефіциту.
    """
    cons_dec = to_liters(consumed_l)
    if cons_dec < Decimal("0.000"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Обсяг спожитого пального не може бути від'ємним."
        )

    start_dec = to_liters(generator.fuel_tank_level_l)
    cap_dec = to_liters(generator.tank_capacity_l)
    expected_after_dec = start_dec - cons_dec
    fuel_shortage_dec = Decimal("0.000")
    tank_deducted_dec = cons_dec

    if actual_end_fuel_l is not None:
        actual_dec = to_liters(actual_end_fuel_l)
        if actual_dec < Decimal("0.000"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Кінцевий залишок пального в баку не може бути від'ємним ({to_float(actual_dec, 3)} л)."
            )
        if actual_dec > cap_dec:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Кінцевий залишок пального ({to_float(actual_dec, 3)} л) перевищує місткість бака ({to_float(cap_dec, 3)} л)."
            )
        if expected_after_dec < Decimal("0.000"):
            fuel_shortage_dec = abs(expected_after_dec)
            tank_deducted_dec = max(Decimal("0.000"), start_dec - actual_dec)
        final_dec = actual_dec
        generator.fuel_tank_level_l = to_float(final_dec, 3)

        diff_dec = actual_dec - expected_after_dec
        if abs(diff_dec) >= Decimal("0.001"):
            await log_audit(
                db=db,
                action="GENERATOR_FUEL_RECONCILED",
                entity_type="Generator",
                entity_id=str(generator.id),
                user_id=user_id,
                details={
                    "context": "STOP",
                    "run_id": run_id,
                    "facility_id": generator.facility_id,
                    "fuel_type": generator.fuel_type,
                    "start_balance_l": str(start_dec),
                    "calculated_consumption_l": str(cons_dec),
                    "expected_balance_l": str(expected_after_dec),
                    "actual_balance_l": str(actual_dec),
                    "difference_l": str(diff_dec),
                    "reason": discrepancy_reason or "Фактичний залишок пального при зупинці генератора"
                },
                ip_address=ip_address
            )
    else:
        if expected_after_dec < Decimal("0.000"):
            fuel_shortage_dec = abs(expected_after_dec)
            final_dec = Decimal("0.000")
            tank_deducted_dec = max(Decimal("0.000"), start_dec)
            generator.fuel_tank_level_l = 0.0
        else:
            final_dec = expected_after_dec
            generator.fuel_tank_level_l = to_float(final_dec, 3)

    if fuel_shortage_dec > Decimal("0.000") and not suppress_deficit_audit:
        await log_audit(
            db=db,
            action="GENERATOR_FUEL_DEFICIT",
            entity_type="Generator",
            entity_id=str(generator.id),
            user_id=user_id,
            details={
                "run_id": run_id,
                "facility_id": generator.facility_id,
                "fuel_type": generator.fuel_type,
                "start_balance_l": to_float(start_dec, 3),
                "end_balance_l": to_float(final_dec, 3),
                "theoretical_consumption_l": to_float(cons_dec, 3),
                "tank_deducted_l": to_float(tank_deducted_dec, 3),
                "fuel_shortage_l": to_float(fuel_shortage_dec, 3),
                "started_empty": start_dec <= Decimal("0.000"),
                "reason": "Напрацювання на надлишку (авто-обнулення бака при зупинці)",
            },
            ip_address=ip_address,
        )

    return {
        "start_fuel_l": to_float(start_dec, 3),
        "end_fuel_l": to_float(final_dec, 3),
        "consumed_l": to_float(cons_dec, 3),
        "tank_deducted_l": to_float(tank_deducted_dec, 3),
        "expected_end_fuel_l": to_float(expected_after_dec, 3),
        "fuel_shortage_l": to_float(fuel_shortage_dec, 3),
    }

