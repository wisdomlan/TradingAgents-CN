import os
import unittest


class MongoDbNamingTests(unittest.TestCase):
    def test_auto_scope_debug_uses_major_instance(self):
        from app.core.config import Settings

        env = {
            "DEBUG": "true",
            "MONGODB_DATABASE": "tradingagentscn",
            "MONGODB_DATABASE_SCOPE": "auto",
            "TRADINGAGENTS_VERSION": "1.2.3",
            "MONGODB_DATABASE_INSTANCE": "devx",
        }

        old = {k: os.environ.get(k) for k in env}
        try:
            os.environ.update(env)
            s = Settings()
            self.assertEqual(s.MONGO_DB, "tradingagentscn_v1_devx")
            identity = s.MONGO_DB_IDENTITY
            self.assertEqual(identity["scope_effective"], "major_instance")
            self.assertEqual(identity["major_version"], "1")
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_auto_scope_prod_uses_explicit(self):
        from app.core.config import Settings

        env = {
            "DEBUG": "false",
            "MONGODB_DATABASE": "tradingagentscn",
            "MONGODB_DATABASE_SCOPE": "auto",
            "TRADINGAGENTS_VERSION": "9.0.0",
        }

        old = {k: os.environ.get(k) for k in env}
        try:
            os.environ.update(env)
            s = Settings()
            self.assertEqual(s.MONGO_DB, "tradingagentscn")
            identity = s.MONGO_DB_IDENTITY
            self.assertEqual(identity["scope_effective"], "explicit")
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_debug_shared_db_requires_explicit_override(self):
        from app.core.config import Settings

        env = {
            "DEBUG": "true",
            "MONGODB_DATABASE": "tradingagentscn",
            "MONGODB_DATABASE_SCOPE": "explicit",
            "ALLOW_SHARED_DB_IN_DEBUG": "false",
        }

        old = {k: os.environ.get(k) for k in env}
        try:
            os.environ.update(env)
            s = Settings()
            self.assertEqual(s.MONGO_DB_IDENTITY["scope_effective"], "explicit")
            self.assertFalse(s.ALLOW_SHARED_DB_IN_DEBUG)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


    def test_sanitizer_removes_illegal_chars(self):
        from app.core.config import _sanitize_mongo_db_name

        self.assertEqual(_sanitize_mongo_db_name("wisdom.lan-win"), "wisdom_lan-win")
        self.assertEqual(_sanitize_mongo_db_name("a b/c\\d\"e$f"), "a_b_c_d_e_f")
        self.assertEqual(_sanitize_mongo_db_name(""), "tradingagentscn")

    def test_sanitizer_is_stable_for_long_names(self):
        from app.core.config import _sanitize_mongo_db_name

        long_name = "x" * 120
        first = _sanitize_mongo_db_name(long_name)
        self.assertEqual(first, _sanitize_mongo_db_name(long_name))
        self.assertLessEqual(len(first), 63)


if __name__ == "__main__":
    unittest.main()
