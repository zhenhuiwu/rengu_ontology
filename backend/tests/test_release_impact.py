from app.modules.versioning.impact import Impact


def test_workshop_presets_block_removal_of_used_properties_relations_and_action_parameters():
    objects = {"item": {"pk": "id", "status": "已发布"}}
    before = {
        "objectTypes": objects,
        "properties": {"item": {"id": {"pk": True}, "flag": {"type": "文本"}}},
        "links": {"related": {"from": "item", "to": "item", "status": "已发布"}},
        "actionTypes": {"update": {"targetKind": "item", "params": [{"api": "flag", "type": "文本"}]}},
    }
    after = {
        **before,
        "properties": {"item": {"id": {"pk": True}}},
        "links": {},
        "actionTypes": {"update": {"targetKind": "item", "params": []}},
    }
    impact = Impact(before, after, {}, {}, {})
    impact.workshop(("workshop", "page-1", "page-1"), {
        "objectType": "item", "filters": {"flag": "open"}, "relationIds": ["related"], "actionIds": ["update"],
    })

    assert {finding["referenceCode"] for finding in impact.issues.values()} == {"item.flag", "related", "update.flag"}
