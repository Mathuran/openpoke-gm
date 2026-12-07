BEGIN TRANSACTION;
CREATE TABLE triggers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent_name TEXT NOT NULL,
            payload TEXT NOT NULL,
            start_time TEXT,
            next_trigger TEXT,
            recurrence_rule TEXT,
            timezone TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
INSERT INTO "triggers" VALUES(1,'Standup','remind me to stand up','2026-12-08T14:00:00Z','2026-12-08T14:00:00Z','DTSTART;TZID=America/Toronto:20261208T090000
RRULE:FREQ=DAILY','America/Toronto','active',NULL,'2026-12-07T14:41:13Z','2026-12-07T14:41:13Z');
INSERT INTO "triggers" VALUES(2,'Dentist','call the dentist','2026-12-09T19:00:00Z','2026-12-09T19:00:00Z',NULL,'America/Toronto','active',NULL,'2026-12-07T14:41:13Z','2026-12-07T14:41:13Z');
CREATE INDEX idx_triggers_agent_next
        ON triggers (agent_name, next_trigger);
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('triggers',2);
COMMIT;
