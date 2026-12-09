from fastapi import APIRouter

from app.api.routes import (
    analysis_agent,
    approvals,
    audit,
    competitor_analysis,
    competitor_imports,
    competitor_products,
    competitor_snapshots,
    competitors,
    conversations,
    documents,
    inventory,
    items,
    knowledge_base_agent,
    knowledge_base_ask,
    knowledge_base_search,
    knowledge_bases,
    login,
    orders,
    product_metrics,
    products,
    promotions,
    sales_performance,
    sales_stats,
    users,
    utils,
)

api_router = APIRouter()
api_router.include_router(login.router)
api_router.include_router(users.router)
api_router.include_router(utils.router)
api_router.include_router(items.router)
api_router.include_router(knowledge_bases.router)
api_router.include_router(documents.router)
api_router.include_router(knowledge_base_search.router)
api_router.include_router(knowledge_base_ask.router)
api_router.include_router(knowledge_base_agent.router)
api_router.include_router(conversations.router)
api_router.include_router(products.router)
api_router.include_router(orders.router)
api_router.include_router(product_metrics.router)
api_router.include_router(inventory.router)
api_router.include_router(promotions.router)
api_router.include_router(sales_stats.router)
api_router.include_router(sales_performance.router)
api_router.include_router(competitors.router)
api_router.include_router(competitor_products.router)
api_router.include_router(competitor_snapshots.router)
api_router.include_router(competitor_imports.router)
api_router.include_router(competitor_analysis.competitor_router)
api_router.include_router(competitor_analysis.product_router)
api_router.include_router(analysis_agent.router)
api_router.include_router(approvals.router)
api_router.include_router(audit.router)
