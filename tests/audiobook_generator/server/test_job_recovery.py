from .test_jobs import Base


class JobRecoveryTests(Base):
    def lookup(self, key, parent=None, expected=200):
        response = self.client.post(
            "/api/jobs/lookup",
            json={"parent_job_id": parent},
            headers={"Idempotency-Key": key},
        )
        self.assertEqual(response.status_code, expected, response.text)
        self.assertNotIn(key, response.text)
        return response.json()

    def test_lookup_is_read_only_and_scoped(self):
        key = "recovery-canary"
        self.assertEqual(self.lookup(key), {"job_id": None})
        self.assertEqual(self.client.get("/api/jobs").json(), [])
        self.upload()
        body = {"book_id": self.bid, "acknowledge_cost": True}
        (self.root / "paid").touch()
        first = self.submit(body, key)
        jid = first["job_id"]
        self.assertEqual(self.lookup(key), {"job_id": jid})
        self.assertEqual(self.lookup(key, jid), {"job_id": None})
        self.assertEqual(self.lookup(key, "create"), {"job_id": None})
        conflict = self.submit(dict(body, inspection_id="changed"), key, expected=409)
        self.assertEqual(conflict["error"]["code"], "idempotency_conflict")
        self.wait(first["detail_url"])
        retry = self.submit(
            {"acknowledge_cost": True}, key, first["detail_url"] + "/retry"
        )
        self.assertEqual(self.lookup(key, jid), {"job_id": retry["job_id"]})
        self.assertEqual(self.lookup(key), {"job_id": jid})
        self.assertEqual(len(self.client.get("/api/jobs").json()), 2)

    def test_lookup_validates_key_and_csrf(self):
        self.lookup("invalid key", expected=422)
        self.client.headers["X-ETA-CSRF"] = "wrong"
        self.lookup("private-canary", expected=403)
