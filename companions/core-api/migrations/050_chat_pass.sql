-- Reference migration. A node does not execute migrations/; the executable form is the last
-- section of bootstrap/B02-sn-core-schema.sql (sn_core.open_turn, the policies
-- a_turn_keeps_to_its_chat, sn_core.guests_chats). The account comes from B02-persistence.sh:
CREATE ROLE sn_turn NOLOGIN;
GRANT sn_turn TO smartnode;
