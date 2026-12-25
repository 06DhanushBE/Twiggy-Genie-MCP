-- Genie chat history. Run in the Supabase SQL editor after 02_commerce.sql. Safe to re-run: drops only these tables.

drop table if exists chat_messages, chat_threads cascade;

-- One row per conversation. `state` is Genie's working memory for the next turn:
-- the model-facing message list, the pending preview (confirmation id) and the yes count.
create table chat_threads (
  id         uuid primary key default gen_random_uuid(),
  user_id    bigint not null references users(id) on delete cascade,
  title      text not null default 'New chat' check (length(title) <= 80),
  state      jsonb not null default '{}',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index chat_threads_user_idx on chat_threads(user_id, updated_at desc);

-- What the user sees: their messages and Genie's replies with the tool-call trace.
create table chat_messages (
  id         bigint generated always as identity primary key,
  thread_id  uuid not null references chat_threads(id) on delete cascade,
  user_id    bigint not null references users(id) on delete cascade,
  role       text not null check (role in ('user', 'assistant')),
  content    text not null default '',
  trace      jsonb not null default '[]',
  order_id   bigint references orders(id) on delete set null,   -- set when this reply placed an order
  created_at timestamptz not null default now()
);
create index chat_messages_thread_idx on chat_messages(thread_id, id);

do $$
declare t text;
begin
  foreach t in array array['chat_threads', 'chat_messages'] loop
    execute format('alter table %I enable row level security', t);
    execute format('revoke all on %I from anon, authenticated', t);
    execute format('grant all on %I to service_role', t);
  end loop;
end $$;
