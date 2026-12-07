BEGIN TRANSACTION;
CREATE TABLE agents (
                    name TEXT PRIMARY KEY,
                    description TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '',
                    entities TEXT NOT NULL DEFAULT '[]',
                    aliases TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    last_used_at TEXT NOT NULL,
                    use_count INTEGER NOT NULL DEFAULT 0
                );
INSERT INTO "agents" VALUES('Email Alice','reply to alice@acme.test about invoice 42','Sent the reply.','["alice@acme.test"]','["invoice"]','active','2026-12-07T14:41:13.528860+00:00','2026-12-07T14:41:13.528860+00:00',1);
COMMIT;
