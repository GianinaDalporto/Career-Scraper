from job_scout.adapters.registry import RUN_GROUP, iter_adapters

CFG = {
    "defaults": {},
    "sources": {
        "day": {"enabled": True, "adapter": "job_scout.adapters.ats.schoolspring:SchoolSpringAdapter", "pipelines": ["onsite"]},
        "night": {
            "enabled": True,
            "adapter": "job_scout.adapters.ats.schoolspring:SchoolSpringAdapter",
            "pipelines": ["onsite"],
            "run_group": "schoolspring_1",
        },
    },
}


def _names():
    return sorted(a.config["name"] for a in iter_adapters(pipeline="onsite", sources_config=CFG))


def test_no_group_fetches_every_source():
    assert _names() == ["day", "night"]


def test_group_fetches_only_its_sources():
    token = RUN_GROUP.set("schoolspring_1")
    try:
        assert _names() == ["night"]
    finally:
        RUN_GROUP.reset(token)


def test_untagged_sources_are_the_main_group():
    token = RUN_GROUP.set("main")
    try:
        assert _names() == ["day"]
    finally:
        RUN_GROUP.reset(token)
