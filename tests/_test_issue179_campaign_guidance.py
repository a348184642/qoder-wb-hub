"""#179: a missing campaign or achievement field is not a finding of ineligibility."""
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _suite_head import bootstrap, check, finish, declare_suite

P, A = bootstrap()
import qoder_tasks as T

declare_suite(__file__, ["qoder_accounts.py", "qoder_tasks.py", "dashboard.html"])


def account(uid="fixture", realm="cn", nickname="重复昵称"):
    return A.Account({"uid": uid, "realm": realm, "nickname": nickname,
                      "accessToken": "fixture-only"})


def raw_activity(**kw):
    row = {"campaignId": "daily", "campaignKey": "daily", "actionType": "CLAIM_BENEFIT",
           "claimStatus": "NOT_ELIGIBLE", "benefit": {"kind": "CREDITS", "amount": 100}}
    row.update(kw)
    return row


def campaign(rows=(), show=True):
    return {"ok": True, "available": True, "show_campaign": show,
            "campaigns": list(rows), "machine_headers": "omitted"}


acc = account()
cases = [
    ("missing", {}, None, "ineligible"),
    ("missing with key", {"requiredAchievementKey": "first_use"}, None, "ineligible"),
    ("non-boolean", {"achievementCompleted": "false", "requiredAchievementKey": "first_use"}, None, "ineligible"),
    ("false without prerequisite", {"achievementCompleted": False}, False, "ineligible"),
    ("explicit false and key", {"achievementCompleted": False, "requiredAchievementKey": "first_use"}, False, "task_required"),
    ("explicit reason", {"unavailableReason": "ACHIEVEMENT_NOT_COMPLETED"}, None, "task_required"),
    ("explicit status", {"claimStatus": "ACHIEVEMENT_NOT_COMPLETED"}, None, "task_required"),
    ("explicit policy denial wins", {"unavailableReason": "RISK_BLOCKED", "achievementCompleted": False,
                                     "requiredAchievementKey": "first_use"}, False, "risk_blocked"),
    ("explicit out of stock", {"unavailableReason": "REDEMPTION_CODE_OUT_OF_STOCK"}, None, "out_of_stock"),
    ("completed achievement", {"achievementCompleted": True, "requiredAchievementKey": "first_use"}, True, "ineligible"),
    ("claimable wins", {"claimStatus": "CLAIMABLE", "achievementCompleted": False,
                         "requiredAchievementKey": "first_use"}, False, "claimable"),
    ("claimed wins", {"claimStatus": "CLAIMED"}, None, "claimed"),
]
for label, fields, achievement, state in cases:
    payload = {"showCampaign": True, "campaigns": [raw_activity(**fields)]}
    with patch.object(acc, "_campaigns_get", return_value=(payload, 200, "")):
        st = acc.campaigns(force=True)
    row = st["campaigns"][0]
    check(label + ": upstream boolean or unknown", row["achievement_completed"] is achievement)
    check(label + ": batch classification", T._campaign_state_cn(row) == state)
    daily = T._campaign_task_row(acc, st, {})
    check(label + ": daily panel only infers real prerequisites",
          ("需先完成成就" in daily["description"]) is (state == "task_required"))
    coupon = {**row, "benefit": {"kind": "COUPON", "amount": 1}}
    extra = T._extra_campaign_rows(acc, campaign([coupon]))[0]["description"]
    check(label + ": coupon prerequisite", ("完成新人任务" in extra) is (state == "task_required"))
    check(label + ": coupon stock must be explicit", ("名额已发完" in extra) is (state == "out_of_stock"))
    if state != "claimable":
        with patch.object(acc, "campaigns", return_value=st), patch.object(A, "native_machine_identity"), \
             patch.object(A.time, "sleep"), patch.object(acc, "claim_campaign") as claim, \
             patch.object(acc, "_stamp_checkin") as stamp:
            result = acc.campaign_checkin(gap=0, only_kinds=("", "CREDITS"))
        check(label + ": no claim or earned credits", not claim.called and result["earned"] == 0)
        check(label + ": no local stamp unless already claimed", stamp.called is (state == "claimed"))
        check(label + ": kickoff advice only for generic no-activity result",
              (A.CAMPAIGN_DESKTOP_LOGIN_HINT in result["message"]) is (state == "ineligible"))

for realm in ("cn", "intl"):
    a = account(realm=realm)
    for show in (True, False):
        desc = T._campaign_task_row(a, campaign(show=show), {})["description"]
        check(realm + str(show) + ": empty list tells web-only users what to do",
              A.CAMPAIGN_DESKTOP_LOGIN_HINT in desc)
        check(realm + str(show) + ": UMID only mentioned for intl hidden list",
              ("UMID" in desc) is (realm == "intl" and not show))

listed, missing, failed = (account(uid) for uid in ("listed", "missing", "failed"))
with patch.object(listed, "campaigns", return_value=campaign([row, row])), \
     patch.object(missing, "campaigns", return_value=campaign()), \
     patch.object(failed, "campaigns", side_effect=TimeoutError):
    rows, _ = T.aggregate_campaign_rows([listed, missing, failed])
    by = rows[0]["accounts_by_state"]
    expected = {"claimed", "not_listed", "query_failed"}
    check("same nickname and duplicate activity do not conceal or double-count accounts",
          set(by) == expected and all(len(names) == 1 for names in by.values()), by)
    pool = SimpleNamespace(accounts=[missing, failed])
    view = T.fetch_tasks_view(pool, uid="all")
    check("default view reports both missing activity and partial query failure",
          "部分账号查询失败" in view["msg"] and A.CAMPAIGN_DESKTOP_LOGIN_HINT in view["msg"], view)
    view = T.fetch_tasks_view(SimpleNamespace(accounts=[failed]), uid="all")
    check("total upstream failure does not suggest first login",
          "活动状态查询失败" in view["msg"] and A.CAMPAIGN_DESKTOP_LOGIN_HINT not in view["msg"], view)

# The documented CLI must not crash before reaching campaign diagnostics
# when upstream reports only one quota package.
import contextlib
import io
cwd = os.getcwd()
try:
    import _diag_campaign as D
finally:
    os.chdir(cwd)
diag_acc = account()
diag_acc.credits = {"remain": 0, "packages": [{"name": "基础", "remain": 0, "size": 1}]}
for reply, expected in ((campaign(show=False), "不能据此判断资格"),
                        ({"ok": False, "error": "fixture timeout"}, "活动查询失败：fixture timeout")):
    out = io.StringIO()
    pool = SimpleNamespace(accounts=[diag_acc], load=lambda: None)
    with contextlib.redirect_stdout(out), patch.object(sys, "argv", ["diag", "--no-local"]), \
         patch.object(A, "AccountPool", return_value=pool), patch.object(A, "native_machine_identity"), \
         patch.object(A, "http_json", return_value={}), patch.object(D, "identity_report", return_value="fixture"), \
         patch.object(diag_acc, "fetch_credits", return_value={"ok": True}), \
         patch.object(diag_acc, "campaigns", return_value=reply), patch.object(diag_acc, "desktop_headers", return_value={}):
        rc = D.main()
    check("CLI supports one package and gives the correct conclusion",
          rc == 0 and "基础: 0/1" in out.getvalue() and expected in out.getvalue())

finish()
