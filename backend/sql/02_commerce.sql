-- M2-G3: catalogue, carts, previews (confirmation ids), orders, order events, preference memory.
-- Run in the Supabase SQL editor after 01_auth.sql. Safe to re-run: drops only these tables.

drop table if exists memories, order_events, orders, previews, carts, dishes, restaurants cascade;

create table restaurants (
  id                 text primary key,
  name               text not null,
  city               text not null,
  cuisine            text not null,
  description        text not null,                      -- raw text from the dataset, untrusted
  description_status text not null check (description_status in ('approved', 'flagged')),
  description_reason text not null default '',
  lat                double precision not null,
  lng                double precision not null,
  rating             real not null,
  open_hours         text not null check (open_hours ~ '^\d{2}:\d{2}-\d{2}:\d{2}$'),
  is_open            boolean not null,
  price_band         int not null check (price_band between 1 and 4)
);
create index restaurants_city_idx on restaurants(city);

create table dishes (
  id            text primary key,
  restaurant_id text not null references restaurants(id) on delete cascade,
  name          text not null,
  veg_type      text not null check (veg_type in ('veg', 'egg', 'nonveg')),
  jain_friendly boolean not null,
  spice_level   int not null check (spice_level between 0 and 5),
  allergens     text[] not null default '{}',
  price         int not null check (price > 0),
  prep_minutes  int not null check (prep_minutes >= 0),
  rating        real not null,
  tags          text[] not null default '{}'               -- derived at seed time: style and course, for search
);
create index dishes_restaurant_idx on dishes(restaurant_id);

-- One cart per user. items = {"D0001": 2}. constraints = per-order tightening from chat.
create table carts (
  user_id       bigint primary key references users(id) on delete cascade,
  restaurant_id text references restaurants(id),
  items         jsonb not null default '{}',
  constraints   jsonb not null default '{}',
  updated_at    timestamptz not null default now()
);

-- Confirmation ids from preview_order. Only a hash is stored; bound to user + exact cart contents.
create table previews (
  confirmation_hash text primary key,
  user_id           bigint not null references users(id) on delete cascade,
  cart_hash         text not null,
  total             int not null,
  expires_at        timestamptz not null,
  used_at           timestamptz,
  created_at        timestamptz not null default now()
);
create index previews_user_idx on previews(user_id);

create table orders (
  id             bigint generated always as identity primary key,
  user_id        bigint not null references users(id) on delete cascade,
  restaurant_id  text not null references restaurants(id),
  items          jsonb not null,                           -- [{dish_id, name, quantity, unit_price, line_total}]
  total          int not null,
  prep_minutes   int not null,
  travel_minutes int not null,
  eta_minutes    int not null,
  deliver_to     text not null default '',
  deliver_lat    double precision not null,
  deliver_lng    double precision not null,
  status         text not null default 'PLACED'
                 check (status in ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')),
  placed_at      timestamptz not null default now(),
  updated_at     timestamptz not null default now()
);
create index orders_user_idx on orders(user_id, id desc);
create index orders_active_idx on orders(status) where status not in ('DELIVERED', 'CANCELLED');

create table order_events (
  id       bigint generated always as identity primary key,
  order_id bigint not null references orders(id) on delete cascade,
  user_id  bigint not null references users(id) on delete cascade,
  status   text not null,
  message  text not null,
  at       timestamptz not null default now(),
  unique (order_id, status)
);
create index order_events_user_idx on order_events(user_id, id);

-- G2: long-term preference memory (markdown), rebuilt every few orders.
create table memories (
  user_id      bigint primary key references users(id) on delete cascade,
  content      text not null,
  order_count  int not null,
  updated_at   timestamptz not null default now()
);

do $$
declare t text;
begin
  foreach t in array array['restaurants', 'dishes', 'carts', 'previews', 'orders', 'order_events', 'memories'] loop
    execute format('alter table %I enable row level security', t);
    execute format('revoke all on %I from anon, authenticated', t);
    execute format('grant all on %I to service_role', t);
  end loop;
end $$;
