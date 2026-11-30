"""Portable rendering contract for overlapping workloads and HTTP routing."""
from pathlib import Path
import subprocess
import unittest

import yaml


class ProgressiveDelivery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        result = subprocess.run([
            "helm", "template", "progressive", "charts/kingdom-workload",
            "--namespace", "test-environment", "-f", "tests/progressive-workloads.yaml",
        ], capture_output=True, text=True, check=True)
        cls.documents = {
            (doc["kind"], doc["metadata"]["name"]): doc
            for doc in yaml.safe_load_all(result.stdout) if doc
        }

    def test_namespaced_routing_resources_use_release_namespace(self):
        for kind, name in (("Gateway", "edge"), ("HTTPRoute", "api-traffic")):
            with self.subTest(kind=kind):
                self.assertEqual(self.documents[kind, name]["metadata"]["namespace"],
                                 "test-environment")

    def test_explicit_namespace_and_cluster_scope_are_preserved(self):
        self.assertEqual(self.documents["HTTPRoute", "explicit-route"]["metadata"]["namespace"],
                         "other-environment")
        self.assertNotIn("namespace", self.documents["GatewayClass", "docker-edge"]["metadata"])

    def test_workload_lifecycle_and_identity_remain_native(self):
        deployment = self.documents["Deployment", "api-stable"]["spec"]
        self.assertEqual(deployment["replicas"], 2)
        self.assertEqual(deployment["strategy"], {
            "type": "RollingUpdate", "rollingUpdate": {"maxUnavailable": 0, "maxSurge": "25%"},
        })
        self.assertEqual(deployment["minReadySeconds"], 5)
        self.assertEqual(deployment["progressDeadlineSeconds"], 600)
        container = deployment["template"]["spec"]["containers"][0]
        env = {entry["name"]: entry for entry in container["env"]}
        self.assertEqual(env["INSTANCE_ID"]["valueFrom"]["fieldRef"]["fieldPath"], "metadata.uid")
        self.assertEqual(env["POD_IP"]["valueFrom"]["fieldRef"]["fieldPath"], "status.podIP")
        self.assertEqual(env["PEER_ADDRESS"]["value"], "http://$(POD_IP):8082")
        self.assertEqual(container["readinessProbe"]["httpGet"]["path"], "/readyz")
        self.assertEqual(container["livenessProbe"]["httpGet"]["path"], "/livez")
        self.assertEqual(container["lifecycle"]["preStop"]["exec"]["command"],
                         ["/app", "drain", "--wait"])
        self.assertEqual(deployment["template"]["spec"]["volumes"],
                         [{"name": "control", "emptyDir": {"medium": "Memory"}}])
        self.assertEqual(self.documents["Deployment", "api-candidate"]["spec"]["replicas"], 0)

    def test_service_weights_are_independent_of_replica_counts(self):
        route = self.documents["HTTPRoute", "api-traffic"]["spec"]
        self.assertEqual(route["rules"][0]["backendRefs"], [
            {"name": "api-stable", "port": 8080, "weight": 95},
            {"name": "api-candidate", "port": 8080, "weight": 5},
        ])
        disabled = self.documents["HTTPRoute", "explicit-route"]["spec"]["rules"][0]
        self.assertEqual([backend["weight"] for backend in disabled["backendRefs"]], [100, 0])
        for name in ("api-stable", "api-candidate"):
            service = self.documents["Service", name]["spec"]
            self.assertEqual(service["type"], "ClusterIP")
            self.assertEqual(service["selector"], {
                "app.kubernetes.io/name": name, "kingdom.dmitrich.com/stack": "progressive-app",
            })
            self.assertEqual(service["ports"], [{"name": "http", "port": 8080, "targetPort": "http"}])


if __name__ == "__main__":
    unittest.main()
