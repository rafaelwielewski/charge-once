-- KEYS: state, recent outcomes, cut-off marker
-- ARGV: healthy (1 or 0), milliseconds the call took, first cooldown in milliseconds
local state, recent, cut_off = KEYS[1], KEYS[2], KEYS[3]
local healthy, took_ms, first_cooldown_ms = ARGV[1] == '1', tonumber(ARGV[2]), tonumber(ARGV[3])

local RECENT_SIZE, RECENT_TTL_MS, MIN_OUTCOMES = 20, 600000, 5
local FIRST_SHARE, STREAK_TO_GROW, MAX_COOLDOWN_MS = 10, 5, 60000

local clock = redis.call('TIME')
local now_ms = clock[1] * 1000 + math.floor(clock[2] / 1000)

-- A call that started before the provider came back describes the outage that already ended.
if now_ms - took_ms < tonumber(redis.call('HGET', state, 'back_at_ms') or 0) then
    return
end

local share = tonumber(redis.call('HGET', state, 'share') or 100)
local must_cut = false

if share == 100 then
    redis.call('LPUSH', recent, ARGV[1])
    redis.call('LTRIM', recent, 0, RECENT_SIZE - 1)
    redis.call('PEXPIRE', recent, RECENT_TTL_MS)
    local outcomes, bad = redis.call('LRANGE', recent, 0, -1), 0
    for _, outcome in ipairs(outcomes) do
        if outcome == '0' then bad = bad + 1 end
    end
    must_cut = not healthy and #outcomes >= MIN_OUTCOMES and bad * 2 >= #outcomes
elseif not healthy then
    must_cut = true
elseif redis.call('HINCRBY', state, 'streak', 1) >= STREAK_TO_GROW then
    share = math.min(share * 2, 100)
    redis.call('HSET', state, 'share', share, 'streak', 0)
    if share == 100 then redis.call('HDEL', state, 'cooldown_ms') end
end

if must_cut then
    local last = tonumber(redis.call('HGET', state, 'cooldown_ms'))
    local cooldown_ms = last and math.min(last * 2, MAX_COOLDOWN_MS) or first_cooldown_ms
    redis.call('HSET', state, 'share', FIRST_SHARE, 'streak', 0,
        'cooldown_ms', cooldown_ms, 'back_at_ms', now_ms + cooldown_ms)
    redis.call('SET', cut_off, 1, 'PX', cooldown_ms)
    redis.call('DEL', recent)
end
