INSERT INTO group_buy_activity
(activity_id, activity_name, discount_id, take_limit_count, target, status, start_time, end_time)
VALUES (100123,'activity','25120207',1,3,1,NOW()-INTERVAL 1 DAY,NOW()+INTERVAL 1 DAY);
INSERT INTO group_buy_discount
(discount_id, discount_name, discount_desc, market_plan, market_expr)
VALUES ('25120207','discount','discount','ZJ','20');
INSERT INTO sc_sku_activity (source,channel,activity_id,goods_id)
VALUES ('s01','c01',100123,'9890001');
INSERT INTO sku (source,channel,goods_id,goods_name,original_price)
VALUES ('s01','c01','9890001','fixture',100.00);
