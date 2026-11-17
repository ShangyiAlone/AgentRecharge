-- Executed by the official PostgreSQL image only on a fresh data volume.
-- Keep the owner password out of the web application's environment.
\getenv app_password APP_DB_PASSWORD
CREATE ROLE recharge_app LOGIN PASSWORD :'app_password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
GRANT CONNECT ON DATABASE recharge TO recharge_app;
GRANT USAGE ON SCHEMA public TO recharge_app;
ALTER DEFAULT PRIVILEGES FOR ROLE recharge_owner IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO recharge_app;
ALTER DEFAULT PRIVILEGES FOR ROLE recharge_owner IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO recharge_app;
