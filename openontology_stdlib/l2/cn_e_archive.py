"""OpenOntology Standard Library — L2 China Electronic Accounting Archive Overlay (``cn_e_archive``).

Orthogonal L2 regulatory overlay extending ``order_to_cash`` via a strict 1:1 companion
entity (``CnElectronicArchiveRecord`` -> ``Ref[O2CReceivableInvoice]``) + hard overlay ``@invariant``
enforcing statutory electronic accounting archive numbering and >= 10-year retention.
"""

from __future__ import annotations

from openontology import (
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Service,
    TxContext,
    field,
    op,
)
from ..l1.order_to_cash import O2CReceivableInvoice, order_to_cash

MIN_STATUTORY_RETENTION_YEARS = 10

cn_e_archive = Ontology(
    "std_cn_e_archive",
    description="中国电子会计档案法域覆层（L2）：电子凭证归档编号、摘要校验与法定最低保管年限红线",
    extends=(order_to_cash,),
)

mod_archive = cn_e_archive.module(
    "cn_e_archive",
    label="电子会计归档覆层",
    description="基于 1:1 伴生实体为标准应收发票叠加电子会计档案归档号与法定保管年限红线",
)


@mod_archive.entity(kind="document")
class CnElectronicArchiveRecord(Entity):
    """电子会计凭证归档伴生记录（与标准应收发票 1:1 关联）。"""

    archive_id: str = field(primary_key=True, description="归档记录主键")
    invoice_id: Ref[O2CReceivableInvoice] = field(index=True, description="关联应收发票")
    archive_no: str = field(description="电子会计归档编号")
    voucher_digest: str = field(default="", description="电子原件防篡改摘要")
    retention_years: int = field(default=30, description="法定保管年限")


@mod_archive.invariant(
    code="CN_ARCHIVE_ISSUED_REQUIRES_RECORD",
    description="已签发或已结清应收发票必须关联有效电子会计归档号且法定保管年限不少于 10 年",
)
def inv_cn_archive_issued_requires_record(ctx: ReadContext) -> None:
    for inv in ctx.query(O2CReceivableInvoice):
        if inv.status not in ("issued", "settled"):
            continue
        recs = ctx.query(CnElectronicArchiveRecord, invoice_id=inv.invoice_id)
        if not recs:
            raise InvariantError(
                f"发票 {inv.invoice_id} 签发前必须登记电子会计档案归档记录",
                code="CN_ARCHIVE_RECORD_REQUIRED",
            )
        rec = recs[0]
        if not rec.archive_no.strip():
            raise InvariantError(f"发票 {inv.invoice_id} 电子归档编号不可为空", code="CN_ARCHIVE_EMPTY_NO")
        if rec.retention_years < MIN_STATUTORY_RETENTION_YEARS:
            raise InvariantError(
                f"发票 {inv.invoice_id} 电子会计档案保管年限 ({rec.retention_years} 年) 不得低于法定 {MIN_STATUTORY_RETENTION_YEARS} 年",
                code="CN_ARCHIVE_RETENTION_TOO_SHORT",
            )


@mod_archive.service
class CnElectronicArchiveService(Service):
    """电子会计凭证归档服务"""

    @op(roles=("ReceivablesAccountant", "admin"), description="为应收发票登记电子会计归档号与保管年限")
    def register_e_archive(
        self,
        tx: TxContext,
        archive_id: str,
        invoice_id: Ref[O2CReceivableInvoice],
        archive_no: str,
        voucher_digest: str = "",
        retention_years: int = 30,
    ) -> str:
        tx.require(O2CReceivableInvoice, invoice_id)
        if not archive_no.strip():
            raise InvariantError("电子归档编号不可为空", code="CN_ARCHIVE_EMPTY_NO")
        if retention_years < MIN_STATUTORY_RETENTION_YEARS:
            raise InvariantError(
                f"电子会计档案法定保管年限不得少于 {MIN_STATUTORY_RETENTION_YEARS} 年",
                code="CN_ARCHIVE_RETENTION_TOO_SHORT",
            )
        tx.add(
            CnElectronicArchiveRecord(
                archive_id=archive_id,
                invoice_id=invoice_id,
                archive_no=archive_no.strip(),
                voucher_digest=voucher_digest.strip(),
                retention_years=int(retention_years),
            )
        )
        return archive_id


__all__ = [
    "cn_e_archive",
    "MIN_STATUTORY_RETENTION_YEARS",
    "CnElectronicArchiveRecord",
    "CnElectronicArchiveService",
]
