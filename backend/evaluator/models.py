from django.db import models

AGENTS = ("dm", "adlane", "group_scout", "source_scout", "home_posts", "crawl", "instagram", "host_health")
TEXT_AGENTS = ("dm", "home_posts", "instagram")


class Scorecard(models.Model):
    """One agent, one week: the deterministic KPIs (they decide) against the week before. The judge only explains."""

    agent = models.CharField(max_length=16, db_index=True)
    week_start = models.DateField(db_index=True, help_text="Monday (Toronto) of the week measured.")
    kpis = models.JSONField(default=dict, help_text="{name: value} for this week.")
    prior = models.JSONField(default=dict, help_text="{name: value} for the week before.")
    main_kpi = models.CharField(max_length=40, blank=True)
    na = models.CharField(max_length=200, blank=True, help_text="Why there are no numbers (no data source yet).")
    judge = models.JSONField(default=dict, blank=True, help_text="{criterion: avg 1-5, n, notes: [...]}. Display only until agreement is 80%.")
    diagnosis = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-week_start", "agent"]
        constraints = [models.UniqueConstraint(fields=["agent", "week_start"], name="evaluator_scorecard_once")]


class JudgeScore(models.Model):
    """The rubric judge's score of one sampled item. `ref` points at the source row, `text` is what was judged."""

    agent = models.CharField(max_length=16, db_index=True)
    week_start = models.DateField(db_index=True)
    ref = models.CharField(max_length=40)
    text = models.TextField()
    scores = models.JSONField(default=dict, help_text="{criterion: 1-5}")
    reasons = models.JSONField(default=dict, help_text="{criterion: short reason}")
    model = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        constraints = [models.UniqueConstraint(fields=["agent", "ref"], name="evaluator_judgescore_once")]


class Label(models.Model):
    """Mohammad's own verdict on a sampled item: the yardstick the judge is checked against."""

    score = models.OneToOneField(JudgeScore, on_delete=models.CASCADE, related_name="label")
    agent = models.CharField(max_length=16, db_index=True)
    verdict = models.CharField(max_length=4, help_text="good or bad.")
    labeled_by = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]


class Change(models.Model):
    """One proposed change. Safe kinds run as an A/B on a share of the traffic; the rest are only messages to Mohammad."""

    PROPOSED, RUNNING, KEPT, ROLLED_BACK, PROPOSAL_ONLY, FAILED = "proposed", "running", "kept", "rolled_back", "proposal_only", "failed"

    agent = models.CharField(max_length=16, db_index=True)
    week_start = models.DateField(db_index=True, help_text="The week whose scorecard led to it.")
    kind = models.CharField(max_length=24, help_text="scout_keywords, source_weights, source_off, ad_winner, or free text for a proposal.")
    title = models.CharField(max_length=200)
    why = models.TextField(blank=True)
    expected = models.CharField(max_length=200, blank=True, help_text="Expected KPI effect.")
    payload = models.JSONField(default=dict, blank=True, help_text="What to apply, validated against the safe list.")
    before = models.JSONField(default=dict, blank=True, help_text="What the setting held before: the rollback.")
    status = models.CharField(max_length=14, default=PROPOSED, db_index=True)
    arm = models.JSONField(default=dict, blank=True, help_text="Who got the change: {cities: [...]} or {pct: 20}.")
    main_kpi = models.CharField(max_length=40, blank=True)
    baseline = models.FloatField(null=True, blank=True)
    result = models.JSONField(default=dict, blank=True, help_text="{treated, control, n_treated, n_control, verdict, reason}")
    started_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]


class Spend(models.Model):
    """Every judge or diagnosis call with its cost, so the weekly cap is a sum, not a guess."""

    week_start = models.DateField(db_index=True)
    purpose = models.CharField(max_length=24)
    model = models.CharField(max_length=64, blank=True)
    tokens_in = models.PositiveIntegerField(default=0)
    tokens_out = models.PositiveIntegerField(default=0)
    usd = models.DecimalField(max_digits=8, decimal_places=4, default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
