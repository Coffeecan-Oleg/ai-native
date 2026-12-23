"""Only synthetic VibeCode replies; no real keys or remote calls."""
import io
import json
import os
from contextlib import redirect_stdout
from unittest import TestCase
from unittest.mock import patch

import httpx

from gateway_mcp.services import application_registry as svc, registry_sync as sync


class Selected(TestCase):
    def setUp(self):
        self.me = dict(type="personal", portal=svc.PORTAL, owner={"userId":"71"},
                       accessMode="READONLY", scopes=[])
        self.calls = []
        self.rows = [dict(id="demo-"+str(i), name="Приложение: Тест "+str(i), author={"name":"Сотрудник"},
                          viewerState="owner", description="private", openUrl="private",
                          server=dict(status="RUNNING",lastDeployedAt="2026-12-01T10:00:00Z"),
                          sources=dict(latestVersionId="v17",latestSavedAt="2026-12-03T11:00:00Z"))
                     for i in range(3)]
        self.names = [self.rows[i]["name"] for i in (0,1)]
        self.enterContext(patch.dict(os.environ,REGISTRY_VIBE_APP_IDS="demo-0,demo-1"))
        self.client = self.enterContext(httpx.Client(transport=httpx.MockTransport(self.request)))

    def request(self,req):
        self.assertEqual((req.method,req.url.host),("GET","vibecode.bitrix24.tech"))
        path = req.url.path
        self.calls.append(path)
        if path == "/v1/me":
            return httpx.Response(200,json=dict(success=True,data=self.me))
        if path == "/v1/applications":
            self.assertEqual(req.url.params["scope"],"mine")
            return httpx.Response(200,json=dict(success=True,data=self.rows,page=1,total=len(self.rows),
                                                 limit=100,truncated=False))
        self.assertIn(path,("/v1/applications/demo-0","/v1/applications/demo-1"))
        return httpx.Response(200,json=dict(success=True,data=self.rows[int(path[-1])]))

    def pull(self):
        return sync.collect(self.client,"71",selected=True)

    def test_selected_only(self):
        items = self.pull()
        self.assertEqual(self.calls,["/v1/me","/v1/applications/demo-0","/v1/applications/demo-1"])
        self.assertEqual(list(items),["demo-0","demo-1"])
        self.assertNotIn("private",json.dumps(items))
        self.assertNotEqual(items["demo-0"]["saved_at"],items["demo-0"]["deployed_at"])

    def test_discovery_only_two_names_and_no_database(self):
        with patch.object(sync.migrations,"connect") as conn:
            matches = sync.collect(self.client,"71",names=self.names)
            self.assertEqual(set(matches),{"demo-0","demo-1"})
            self.assertEqual(set(matches["demo-0"]),{"title","author"})
            self.assertEqual(self.calls,["/v1/me","/v1/applications"])
            with patch.object(sync,"_fetch",return_value=matches),redirect_stdout(io.StringIO()) as out:
                self.assertEqual(sync.run(0,names=self.names),0)
                self.assertEqual(json.loads(out.getvalue())["candidates"],matches)
            conn.assert_not_called()

    def test_ambiguous_or_missing(self):
        for title in [self.names[0],"Не найден"]:
            self.rows[1]["name"]=title
            with self.assertRaises(sync.Rejected):
                sync.collect(self.client,"71",names=self.names)

    def test_invalid_selection_never_falls_back_to_full_feed(self):
        for setting in ["","one","a,a","a,b,c","a,../b"," a, ","a,b?c"]:
            with patch.dict(os.environ,REGISTRY_VIBE_APP_IDS=setting), self.assertRaises(sync.Rejected):
                self.pull()
        self.assertEqual(set(self.calls),{"/v1/me"})

    def test_wrong_owner_and_id(self):
        self.rows[1]["viewerState"]="shared"
        with self.assertRaises(sync.Rejected):
            self.pull()
        self.rows[1].update(viewerState="owner",id="demo-0")
        with self.assertRaises(sync.Rejected):
            self.pull()

    def test_deploy_time_must_include_zone(self):
        self.rows[0]["server"]["lastDeployedAt"]="2026-12-22"
        with self.assertRaises(sync.Rejected):
            self.pull()

    def test_empty_times_do_not_invent_release(self):
        self.rows[0].update(server=None,sources=None)
        item = self.pull()["demo-0"]
        self.assertIsNone(item["status"])
        self.assertIsNone(item["saved_at"])
        self.assertIsNone(item["deployed_at"])

    def test_no_access_through_changed_key(self):
        for change in (dict(accessMode="READWRITE"),dict(scopes=["crm"]),dict(owner={"userId":"99"})):
            with patch.dict(self.me,change), self.assertRaises(sync.Rejected):
                self.pull()
        self.assertEqual(set(self.calls),{"/v1/me"})

    def test_scheduled_two_runs(self):
        with patch.object(sync,"once",return_value={"outcome":"ok"}) as run, \
                patch.object(sync.time,"sleep",side_effect=[None,StopIteration]) as sleep, \
                redirect_stdout(io.StringIO()), self.assertRaises(StopIteration):
            sync.run(60,selected=True)
        self.assertEqual(run.call_count,2)
        self.assertTrue(all(c.kwargs==dict(selected=True) for c in run.call_args_list))
        sleep.assert_called_with(3600)

    def test_selected_never_compares_manual_version_to_save_number(self):
        items = self.pull()
        rows = [dict(title=item['title'], owner_name=item['author'], proposed_id=key, linked_id=key,
                     stage='live', version='v8') for key, item in items.items()]
        self.assertFalse(svc.compare(rows,dict(items=items,source='vibecode:selected')))

    def test_preview_cannot_run_on_timer(self):
        with patch.object(sync,'_fetch') as fetch, redirect_stdout(io.StringIO()):
            self.assertEqual(sync.run(60,names=self.names),1)
            fetch.assert_not_called()
