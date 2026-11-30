"""Application artifacts plug into the existing transactional package installer."""

from app.modules.delivery import baseline_assets, eval_assets, logic_assets, workshop_assets

MODULES = (eval_assets, logic_assets, workshop_assets, baseline_assets)

ADAPTERS = {
    kind: module
    for module in MODULES
    for kind in module.KINDS
}
PAGES = {kind: module.PAGES[kind] for kind, module in ADAPTERS.items()}
FORMAT = "rengu.definition-package.v2"


async def inventory(session, user):
    result = []
    for module in MODULES:
        result.extend(await module.inventory(session, user))
    return result
