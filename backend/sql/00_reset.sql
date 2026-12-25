-- Drops EVERY Twiggy table (all users, orders, chats and the catalogue). Run first, then 01, 02, 03,
-- then `python seed.py` to reload restaurants and dishes.
drop table if exists
  chat_messages, chat_threads,
  memories, order_events, orders, previews, carts, dishes, restaurants,
  email_reverts, oauth_codes, oauth_requests, oauth_clients, tokens, web_sessions, email_codes,
  sessions, profiles, users
cascade;
