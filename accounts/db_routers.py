class MeloneStayUserRouter:
    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if db == "live_menu":
            return app_label == "accounts" and model_name == "melonestayuser"
        return None
