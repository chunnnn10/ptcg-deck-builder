-- Additive upgrade. Never infer an owner, a source document or an ordering of
-- old snapshots. The cut-over baseline copies TEXT verbatim (even bad JSON).
BEGIN;
ALTER TABLE user_workspace
    ADD COLUMN IF NOT EXISTS revision bigint NOT NULL DEFAULT 1 CHECK (revision > 0),
    ADD COLUMN IF NOT EXISTS card_count integer CHECK (card_count >= 0),
    ADD COLUMN IF NOT EXISTS deleted_at timestamp;
ALTER TABLE user_workspace_timeline
    ADD COLUMN IF NOT EXISTS revision bigint CHECK (revision > 0),
    ADD COLUMN IF NOT EXISTS name varchar,
    ADD COLUMN IF NOT EXISTS item_type varchar CHECK (item_type IN ('folder','deck')),
    ADD COLUMN IF NOT EXISTS parent_id varchar,
    ADD COLUMN IF NOT EXISTS sort_order integer,
    ADD COLUMN IF NOT EXISTS is_deleted boolean NOT NULL DEFAULT false;
CREATE UNIQUE INDEX IF NOT EXISTS uq_document_revision ON user_workspace_timeline(item_id,user_id,revision);
INSERT INTO user_workspace_timeline
    (id,item_id,user_id,revision,action,source,content_json,card_count,created_at,name,item_type,parent_id,sort_order,is_deleted)
SELECT gen_random_uuid()::text,id,user_id,revision,'升級基準','migration_010',content,card_count,
       updated_at,name,item_type,parent_id,sort_order,deleted_at IS NOT NULL
FROM user_workspace WHERE content IS NOT NULL AND revision=1 AND card_count IS NULL AND deleted_at IS NULL
ON CONFLICT (item_id,user_id,revision) DO NOTHING;

-- decks is the link and its current read projection. Legacy links never gain a
-- source or pointer; even identical names/contents are not proof of identity.
ALTER TABLE decks
    ADD COLUMN IF NOT EXISTS source_item_id varchar,
    ADD COLUMN IF NOT EXISTS current_release_id varchar,
    ADD COLUMN IF NOT EXISTS share_revision bigint NOT NULL DEFAULT 1 CHECK (share_revision > 0),
    ADD COLUMN IF NOT EXISTS revoked_at timestamp;
CREATE UNIQUE INDEX IF NOT EXISTS uq_share_source ON decks(id,user_id,source_item_id);
CREATE INDEX IF NOT EXISTS idx_shares_by_document ON decks(user_id,source_item_id);
CREATE INDEX IF NOT EXISTS idx_share_code_upper ON decks(upper(id));
CREATE TABLE IF NOT EXISTS deck_releases (
    id varchar PRIMARY KEY,
    share_id varchar NOT NULL CHECK (share_id ~ '^[A-Z0-9]{6}$'),
    user_id varchar NOT NULL,
    item_id varchar NOT NULL,
    source_revision bigint NOT NULL,
    share_revision bigint NOT NULL CHECK (share_revision > 0),
    name varchar NOT NULL,
    content text NOT NULL CHECK (content IS JSON ARRAY),
    document jsonb NOT NULL CHECK (jsonb_typeof(document)='object'),
    validation jsonb NOT NULL CHECK (validation @> '{"ok":true,"format":"standard"}'),
    created_at timestamp NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT uq_share_revision UNIQUE (share_id,share_revision), UNIQUE (id,share_id),
    CONSTRAINT release_link FOREIGN KEY (share_id,user_id,item_id) REFERENCES decks(id,user_id,source_item_id)
        ON DELETE CASCADE,
    CONSTRAINT release_snapshot FOREIGN KEY (item_id,user_id,source_revision)
        REFERENCES user_workspace_timeline(item_id,user_id,revision)
        DEFERRABLE INITIALLY DEFERRED
);
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='decks'::regclass AND conname='share_pointer') THEN
        ALTER TABLE decks ADD CONSTRAINT share_pointer FOREIGN KEY (current_release_id,id)
            REFERENCES deck_releases(id,share_id) DEFERRABLE INITIALLY DEFERRED,
        ADD CONSTRAINT share_link CHECK (
            (source_item_id IS NULL AND current_release_id IS NULL) OR
            (source_item_id IS NOT NULL AND current_release_id IS NOT NULL AND user_id IS NOT NULL
             AND is_public IS NOT NULL AND is_public IN (0,1)));
    END IF;
END $$;
CREATE TABLE IF NOT EXISTS workspace_requests (
    id varchar PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id varchar NOT NULL CONSTRAINT request_owner REFERENCES users(id) ON DELETE CASCADE,
    operation text NOT NULL,
    request_id varchar(128) NOT NULL CHECK (request_id <> ''),
    payload_hash text NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
    result_json jsonb NOT NULL CHECK (result_json @> '{"success":true}'),
    created_at timestamp NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT uq_workspace_request UNIQUE (user_id,operation,request_id)
);

-- A document delete is a new revision, not a physical purge. Account deletion
-- is the exception: remove both old/new links and their releases in that xact.
CREATE OR REPLACE FUNCTION purge_user_shares() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM decks WHERE user_id = OLD.id;
    RETURN OLD;
END $$;
CREATE OR REPLACE TRIGGER purge_user_shares AFTER DELETE ON users
    FOR EACH ROW EXECUTE FUNCTION purge_user_shares();
CREATE OR REPLACE FUNCTION immutable_document_snapshot() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='DELETE' AND NOT EXISTS (SELECT FROM users WHERE id=OLD.user_id) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'Immutable document snapshot';
END $$;
CREATE OR REPLACE TRIGGER immutable_release BEFORE UPDATE OR DELETE ON deck_releases
    FOR EACH ROW EXECUTE FUNCTION immutable_document_snapshot();
CREATE OR REPLACE TRIGGER immutable_revision BEFORE UPDATE OR DELETE ON user_workspace_timeline
    FOR EACH ROW WHEN (OLD.revision IS NOT NULL) EXECUTE FUNCTION immutable_document_snapshot();
COMMIT;
