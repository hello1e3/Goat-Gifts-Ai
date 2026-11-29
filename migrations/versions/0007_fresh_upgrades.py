"""Fresh Telegram Gift upgrades observed from a public event stream."""
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''CREATE TABLE gift_upgrades (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        source text NOT NULL, external_id text NOT NULL,
        event_at timestamptz NOT NULL, observed_at timestamptz NOT NULL DEFAULT now(),
        title text NOT NULL, slug text, gift_number integer,
        model text, backdrop text, symbol text, owner_name text, image text,
        market_floor numeric, matched_listings integer NOT NULL DEFAULT 0,
        liquidity_score integer NOT NULL DEFAULT 0 CHECK(liquidity_score BETWEEN 0 AND 100),
        raw jsonb NOT NULL DEFAULT '{}'::jsonb,
        UNIQUE(source, external_id)
    )''')
    op.execute('CREATE INDEX gift_upgrades_recent ON gift_upgrades(event_at DESC)')
    op.execute('CREATE INDEX gift_upgrades_backdrop ON gift_upgrades(lower(backdrop))')
    op.execute('CREATE INDEX gift_upgrades_liquidity ON gift_upgrades(liquidity_score DESC,event_at DESC)')


def downgrade():
    op.execute('DROP TABLE gift_upgrades')
