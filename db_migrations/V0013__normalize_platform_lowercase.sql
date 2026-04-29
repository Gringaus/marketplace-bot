-- Нормализация platform в products: привести к нижнему регистру
UPDATE t_p37499172_marketplace_bot.products
SET platform = LOWER(platform)
WHERE platform != LOWER(platform);

-- Нормализация platform в sync_log (на случай старых записей)
UPDATE t_p37499172_marketplace_bot.sync_log
SET platform = LOWER(platform)
WHERE platform != LOWER(platform);
