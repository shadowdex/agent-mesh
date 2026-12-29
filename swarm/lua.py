"""Redis scripts, for state changes that must not be split."""

# KEYS: task. ARGV: done field, owner, active status, stage.
BEGIN = """
if redis.call('EXISTS', KEYS[1]) == 0 then return -1 end
if redis.call('HEXISTS', KEYS[1], ARGV[1]) == 1 then return 0 end
redis.call('HSET', KEYS[1], 'owner', ARGV[2],
           'status', ARGV[3], 'stage', ARGV[4])
return redis.call('HINCRBY', KEYS[1], 'attempts', 1)
"""

# Save a result and enqueue the follow-up together, if we still own the task.
# KEYS: task, follow-up stream.
# ARGV: owner, done field, result, status, follow-up job or '', field, value...
FINISH = """
if redis.call('HGET', KEYS[1], 'owner') ~= ARGV[1] then return 0 end
if redis.call('HEXISTS', KEYS[1], ARGV[2]) == 1 then return 0 end
redis.call('HSET', KEYS[1], ARGV[2], ARGV[3], 'result', ARGV[3],
           'status', ARGV[4], 'attempts', 0)
for i = 6, #ARGV, 2 do
  redis.call('HSET', KEYS[1], ARGV[i], ARGV[i + 1])
end
if ARGV[5] ~= '' then redis.call('XADD', KEYS[2], '*', 'job', ARGV[5]) end
return 1
"""

# Reset the idle time of our own entry, unless another worker took the task.
# KEYS: task, stream. ARGV: owner, group, consumer, entry id.
TOUCH = """
if redis.call('HGET', KEYS[1], 'owner') ~= ARGV[1] then return 0 end
redis.call('XCLAIM', KEYS[2], ARGV[2], ARGV[3], 0, ARGV[4], 'JUSTID')
return 1
"""

# Park a paused job and give the attempt back.
# KEYS: task, scheduled set, stream.
# ARGV: owner, due time, member, group, entry id, status.
DEFER = """
if redis.call('HGET', KEYS[1], 'owner') ~= ARGV[1] then return 0 end
redis.call('ZADD', KEYS[2], ARGV[2], ARGV[3])
redis.call('HINCRBY', KEYS[1], 'attempts', -1)
redis.call('HSET', KEYS[1], 'status', ARGV[6])
redis.call('XACK', KEYS[3], ARGV[4], ARGV[5])
return 1
"""

# Put back the job of a worker that was stopped, without costing an attempt.
# KEYS: task, stream. ARGV: agent id, done field, job, group, entry id.
REQUEUE = """
local owner = redis.call('HGET', KEYS[1], 'owner') or ''
if string.sub(owner, 1, #ARGV[1] + 1) ~= ARGV[1] .. ':' then return 0 end
if redis.call('HEXISTS', KEYS[1], ARGV[2]) == 1 then return 0 end
redis.call('XADD', KEYS[2], '*', 'job', ARGV[3])
redis.call('HINCRBY', KEYS[1], 'attempts', -1)
redis.call('HSET', KEYS[1], 'status', 'queued', 'owner', '')
redis.call('XACK', KEYS[2], ARGV[4], ARGV[5])
return 1
"""

# Versions are never overwritten. A guess does not replace a verified fact.
# KEYS: index, counters. ARGV: name, payload, key stem, kind.
REMEMBER = """
local version = redis.call('HINCRBY', KEYS[2], ARGV[1], 1)
redis.call('SET', ARGV[3] .. ':' .. version, ARGV[2])
local current = redis.call('HGET', KEYS[1], ARGV[1])
if current and ARGV[4] ~= 'fact' then
  local known = redis.call('GET', ARGV[3] .. ':' .. current)
  if known and cjson.decode(known).kind == 'fact' then return version end
end
redis.call('HSET', KEYS[1], ARGV[1], version)
return version
"""

# KEYS: scheduled set. ARGV: now.
PROMOTE = """
local due = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1],
                       'LIMIT', 0, 10)
for _, member in ipairs(due) do
  local item = cjson.decode(member)
  redis.call('XADD', item.stream, '*', 'job', item.job)
  redis.call('ZREM', KEYS[1], member)
end
return #due
"""
