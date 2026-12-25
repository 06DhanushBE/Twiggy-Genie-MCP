-- M1: accounts, profiles, email codes, web logins, bearer tokens and OAuth for MCP clients.
-- Run in the Supabase SQL editor after 00_reset.sql. Safe to re-run: it drops only its own tables.

drop table if exists email_reverts, oauth_codes, oauth_requests, oauth_clients, tokens, web_sessions,
  email_codes, profiles, sessions, users cascade;

create table users (
  id                  bigint generated always as identity primary key,
  email               text unique check (email = lower(email)),  -- null only for eval users
  password_hash       text,                                       -- null only for eval users
  display_name        text not null default '' check (length(display_name) <= 60),
  email_verified_at   timestamptz,
  password_changed_at timestamptz,
  is_eval             boolean not null default false,
  created_at          timestamptz not null default now(),
  check (is_eval or (email is not null and password_hash is not null))
);

create table profiles (
  user_id    bigint primary key references users(id) on delete cascade,
  diet       text not null check (diet in ('veg', 'jain', 'eggetarian', 'nonveg')),
  allergens  text[] not null default '{}',
  city       text not null check (city in ('Bengaluru', 'Mumbai', 'Delhi', 'Hyderabad', 'Chennai', 'Pune')),
  address    text not null default '' check (length(address) <= 300),
  lat        double precision check (lat between -90 and 90),
  lng        double precision check (lng between -180 and 180),
  budget     integer check (budget > 0),
  updated_at timestamptz not null default now(),
  check ((lat is null) = (lng is null))
);

-- 6-digit codes sent by email. Only an HMAC of the code is stored.
create table email_codes (
  id         bigint generated always as identity primary key,
  user_id    bigint not null references users(id) on delete cascade,
  email      text not null,
  purpose    text not null check (purpose in ('verify_email', 'reset_password', 'change_email_old', 'change_email_new')),
  code_hash  text not null,
  attempts   integer not null default 0,
  expires_at timestamptz not null,
  used_at    timestamptz,
  created_at timestamptz not null default now()
);
create index email_codes_lookup_idx on email_codes(email, purpose, created_at desc);

-- Browser logins (HttpOnly cookie). Used by the account pages, the OAuth consent page and Genie.
create table web_sessions (
  token_hash text primary key,
  user_id    bigint not null references users(id) on delete cascade,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null,
  revoked_at timestamptz
);
create index web_sessions_user_idx on web_sessions(user_id);

-- Bearer tokens accepted by /mcp and /api. OAuth issues access + refresh pairs that share pair_id.
create table tokens (
  token_hash text primary key,
  user_id    bigint not null references users(id) on delete cascade,
  kind       text not null check (kind in ('access', 'refresh', 'eval', 'genie')),
  client_id  text not null,
  pair_id    text,
  scopes     text[] not null default '{}',
  resource   text,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null,
  revoked_at timestamptz
);
create index tokens_user_idx on tokens(user_id, client_id);
create index tokens_pair_idx on tokens(pair_id);

-- OAuth clients registered through dynamic client registration (Claude, Cursor, MCP Inspector).
create table oauth_clients (
  client_id  text primary key,
  info       jsonb not null,
  created_at timestamptz not null default now()
);

-- An /authorize request waiting for the user to log in and approve.
create table oauth_requests (
  id_hash    text primary key,
  client_id  text not null references oauth_clients(client_id) on delete cascade,
  params     jsonb not null,
  expires_at timestamptz not null
);

-- One-time authorization codes, bound to client, redirect URI and PKCE challenge.
create table oauth_codes (
  code_hash      text primary key,
  client_id      text not null references oauth_clients(client_id) on delete cascade,
  user_id        bigint not null references users(id) on delete cascade,
  params         jsonb not null,
  expires_at     timestamptz not null,
  used_at        timestamptz
);

-- "This wasn't me" links sent to the old address after an email change.
create table email_reverts (
  token_hash text primary key,
  user_id    bigint not null references users(id) on delete cascade,
  old_email  text not null,
  new_email  text not null,
  expires_at timestamptz not null,
  used_at    timestamptz
);

-- Only the backend (secret key, which bypasses RLS) may touch these tables.
do $$
declare t text;
begin
  foreach t in array array['users', 'profiles', 'email_codes', 'web_sessions', 'tokens',
                           'oauth_clients', 'oauth_requests', 'oauth_codes', 'email_reverts'] loop
    execute format('alter table %I enable row level security', t);
    execute format('revoke all on %I from anon, authenticated', t);
    execute format('grant all on %I to service_role', t);
  end loop;
end $$;
