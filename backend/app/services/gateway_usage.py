"""Service for recording request audit logs and computing user-scoped usage metrics."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import Float, String, case, cast, func, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.gateway_request_log import GatewayRequestLog
from app.models.user import User
from app.schemas.gateway_usage import (
    GatewayRequestLogsListResponse,
    GatewayUsageSummaryResponse,
    ProviderUsageMetrics,
)


class GatewayUsageService:
    """Audit logging and usage analytics service."""

    async def record_request(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        virtual_api_key_id: uuid.UUID | None,
        provider_credential_id: uuid.UUID | None,
        provider: str,
        provider_model_id: str,
        gateway_model_id: str,
        request_id: str,
        status: str,
        status_code: int,
        latency_ms: int,
        streaming: bool = False,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        total_tokens: int | None = None,
        error_code: str | None = None,
        error_summary: str | None = None,
        commit: bool = True,
    ) -> GatewayRequestLog:
        """Record an immutable gateway request log entry without storing sensitive prompt content."""
        if (
            total_tokens is None
            and input_tokens is not None
            and output_tokens is not None
        ):
            total_tokens = input_tokens + output_tokens

        log = GatewayRequestLog(
            user_id=user_id,
            virtual_api_key_id=virtual_api_key_id,
            provider_credential_id=provider_credential_id,
            provider=provider,
            provider_model_id=provider_model_id,
            gateway_model_id=gateway_model_id,
            request_id=request_id,
            status=status,
            status_code=status_code,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            latency_ms=latency_ms,
            streaming=streaming,
            error_code=error_code,
            error_summary=error_summary,
            created_at=datetime.now(UTC),
        )
        db.add(log)
        if commit:
            await db.commit()
        return log

    async def get_usage_summary(
        self,
        db: AsyncSession,
        user: User,
        provider: str | None = None,
    ) -> GatewayUsageSummaryResponse:
        """Compute aggregated usage statistics strictly for the authenticated user."""
        base_filter = [GatewayRequestLog.user_id == user.id]
        if provider:
            base_filter.append(GatewayRequestLog.provider == provider.strip().lower())

        # Fetch totals plus provider/model breakdowns in one round trip. The
        # production database is cross-region, so two otherwise-cheap extra
        # queries cost far more than this UNION ALL does inside PostgreSQL.
        totals_stmt = select(
            literal("totals").label("row_kind"),
            cast(literal(None), String).label("group_key"),
            func.count(GatewayRequestLog.id).label("total_requests"),
            func.sum(
                case((GatewayRequestLog.status == "success", 1), else_=0)
            ).label("successful_requests"),
            func.sum(
                case((GatewayRequestLog.status != "success", 1), else_=0)
            ).label("failed_requests"),
            func.coalesce(func.sum(GatewayRequestLog.input_tokens), 0).label(
                "input_tokens"
            ),
            func.coalesce(func.sum(GatewayRequestLog.output_tokens), 0).label(
                "output_tokens"
            ),
            func.coalesce(func.sum(GatewayRequestLog.total_tokens), 0).label(
                "total_tokens"
            ),
            func.coalesce(func.avg(GatewayRequestLog.latency_ms), 0.0).label("avg_lat"),
        ).where(*base_filter)

        prov_stmt = (
            select(
                literal("provider").label("row_kind"),
                GatewayRequestLog.provider.label("group_key"),
                func.count(GatewayRequestLog.id).label("total_requests"),
                literal(0).label("successful_requests"),
                literal(0).label("failed_requests"),
                func.coalesce(func.sum(GatewayRequestLog.input_tokens), 0).label(
                    "input_tokens"
                ),
                func.coalesce(func.sum(GatewayRequestLog.output_tokens), 0).label(
                    "output_tokens"
                ),
                func.coalesce(func.sum(GatewayRequestLog.total_tokens), 0).label(
                    "total_tokens"
                ),
                cast(literal(0.0), Float).label("avg_lat"),
            )
            .where(*base_filter)
            .group_by(GatewayRequestLog.provider)
        )

        model_stmt = (
            select(
                literal("model").label("row_kind"),
                GatewayRequestLog.gateway_model_id.label("group_key"),
                func.count(GatewayRequestLog.id).label("total_requests"),
                literal(0).label("successful_requests"),
                literal(0).label("failed_requests"),
                literal(0).label("input_tokens"),
                literal(0).label("output_tokens"),
                literal(0).label("total_tokens"),
                cast(literal(0.0), Float).label("avg_lat"),
            )
            .where(*base_filter)
            .group_by(GatewayRequestLog.gateway_model_id)
        )

        rows = (await db.execute(union_all(totals_stmt, prov_stmt, model_stmt))).all()
        totals_row = next(row for row in rows if row.row_kind == "totals")
        total_requests = int(totals_row.total_requests or 0)
        successful = int(totals_row.successful_requests or 0)
        failed = int(totals_row.failed_requests or 0)
        total_in = int(totals_row.input_tokens or 0)
        total_out = int(totals_row.output_tokens or 0)
        total_tok = int(totals_row.total_tokens or 0)
        avg_lat = float(totals_row.avg_lat or 0.0)

        provider_metrics = {
            row.group_key: ProviderUsageMetrics(
                total_requests=int(row.total_requests or 0),
                total_tokens=int(row.total_tokens or 0),
                input_tokens=int(row.input_tokens or 0),
                output_tokens=int(row.output_tokens or 0),
            )
            for row in rows
            if row.row_kind == "provider"
        }
        by_model = {
            row.group_key: int(row.total_requests or 0)
            for row in rows
            if row.row_kind == "model"
        }

        return GatewayUsageSummaryResponse(
            total_requests=total_requests,
            successful_requests=successful,
            failed_requests=failed,
            total_input_tokens=total_in,
            total_output_tokens=total_out,
            total_tokens=total_tok,
            average_latency_ms=round(avg_lat, 2),
            by_provider=provider_metrics,
            by_model=by_model,
        )

    async def get_request_logs(
        self,
        db: AsyncSession,
        user: User,
        limit: int = 50,
        offset: int = 0,
        provider: str | None = None,
        status: str | None = None,
    ) -> GatewayRequestLogsListResponse:
        """Fetch paginated request logs scoped to the authenticated user."""
        query = select(GatewayRequestLog).where(GatewayRequestLog.user_id == user.id)
        if provider:
            query = query.where(GatewayRequestLog.provider == provider.strip().lower())
        if status:
            query = query.where(GatewayRequestLog.status == status.strip().lower())

        # Window count returns pagination metadata with the page in one round
        # trip instead of issuing a separate cross-region COUNT query.
        paged_stmt = (
            query.add_columns(func.count().over().label("total_count"))
            .order_by(GatewayRequestLog.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        res = await db.execute(paged_stmt)
        rows = res.all()
        records = [row[0] for row in rows]
        total = int(rows[0].total_count) if rows else 0

        return GatewayRequestLogsListResponse(
            total=total,
            limit=limit,
            offset=offset,
            logs=records,
        )


# Singleton instance
gateway_usage_service = GatewayUsageService()


def get_gateway_usage_service() -> GatewayUsageService:
    """FastAPI dependency provider for GatewayUsageService."""
    return gateway_usage_service
