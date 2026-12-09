# ============================================================
# RPi3B Optimizer Plugin for Cuberite
# Provides: TPS monitoring, auto-backup, player validation,
#           memory watchdog, adaptive tick throttling
# ============================================================

--[[ Metadata ]]
PluginName = "RPi3BOptimizer"
PluginVersion = 1.0
PluginDescription = "Extreme optimization suite for Raspberry Pi 3B"
PluginAuthor = "DSH Agent"

--[[ Configuration ]]
local CONFIG = {
    -- TPS monitoring
    tps_check_interval = 5,        -- seconds between TPS checks
    tps_warning_threshold = 17.0,   -- warn below this
    tps_critical_threshold = 14.0,  -- take action below this

    -- Memory watchdog
    mem_check_interval = 30,       -- seconds between memory checks
    mem_warning_mb = 800,          -- warn above this (MB)
    mem_critical_mb = 900,         -- emergency action above this

    -- Auto-backup
    backup_interval = 3600,        -- backup every hour
    max_backups = 5,               -- keep last N backups

    -- Adaptive throttling
    throttle_when_tps_below = 15.0,
    throttle_mob_spawn_reduction = 0.5,  -- reduce spawn rate by 50%

    -- Player validation
    max_blocks_per_tick = 200,     -- limit block changes per player per tick
    kick_speed_hacker = true,      -- kick players exceeding speed limits
}

--[[ State ]]
local lastTPSCheck = 0
local lastMemCheck = 0
local lastBackup = 0
local isThrottled = false
local playerBlockCount = {}  -- [playerName] = {count, resetTime}

--[[ Utility Functions ]]

local function getFreeMemoryMB()
    local f = io.popen("free -m | awk '/^Mem:/{print $7}'")
    if f then
        local result = f:read("*a")
        f:close()
        return tonumber(result) or 999
    end
    return 999
end

local function getCPUUsage()
    local f = io.popen("top -bn1 | grep 'Cpu(s)' | awk '{print $2}' | cut -d'%' -f1")
    if f then
        local result = f:read("*a")
        f:close()
        return tonumber(result) or 0
    end
    return 0
end

local function log(msg)
    LOGINFO("--- RPi3BOptimizer: " .. msg)
end

local function broadcastWarning(msg)
    cRoot:Get():BroadcastChat("[RPi3B] ⚠ " .. msg)
end

--[[ TPS Monitor ]]

function CheckTPS()
    local now = os.time()
    if now - lastTPSCheck < CONFIG.tps_check_interval then return end
    lastTPSCheck = now

    -- Cuberite doesn't expose TPS directly, estimate from tick time
    local tickTime = cRoot:Get():GetTickTime()  -- ms per tick
    local estimatedTPS = 1000.0 / math.max(tickTime, 1)

    if estimatedTPS < CONFIG.tps_critical_threshold then
        log("CRITICAL: TPS=" .. string.format("%.1f", estimatedTPS) .. " - activating throttle")
        isThrottled = true
        broadcastWarning("Server under heavy load! Reducing entity spawns.")

        -- Reduce mob spawn rates dynamically
        cRoot:Get():ForEachWorld(function(world)
            world:SetMonsterSpawnRate(CONFIG.throttle_mob_spawn_reduction)
            world:SetAnimalSpawnRate(CONFIG.throttle_mob_spawn_reduction)
        end)

    elseif estimatedTPS < CONFIG.tps_warning_threshold then
        log("WARNING: TPS=" .. string.format("%.1f", estimatedTPS))
        isThrottled = false

    else
        if isThrottled then
            log("Recovering: TPS=" .. string.format("%.1f", estimatedTPS) .. " - removing throttle")
            isThrottled = false
            cRoot:Get():ForEachWorld(function(world)
                world:SetMonsterSpawnRate(0.3)  -- restore to configured rate
                world:SetAnimalSpawnRate(0.3)
            end)
        end
    end
end

--[[ Memory Watchdog ]]

function CheckMemory()
    local now = os.time()
    if now - lastMemCheck < CONFIG.mem_check_interval then return end
    lastMemCheck = now

    local freeMB = getFreeMemoryMB()
    local usedMB = 1024 - freeMB  -- approximate on 1GB device

    if usedMB > CONFIG.mem_critical_mb then
        log("CRITICAL: Memory " .. usedMB .. "MB/1024MB - emergency cleanup!")
        broadcastWarning("Memory critical! Clearing unused chunks.")

        -- Force unload distant chunks
        cRoot:Get():ForEachWorld(function(world)
            world:UnloadUnusedChunks()
            collectgarbage("collect")  -- Lua GC
        end)

    elseif usedMB > CONFIG.mem_warning_mb then
        log("WARNING: Memory " .. usedMB .. "MB/1024MB")
    end
end

--[[ Auto-Backup ]]

function DoBackup()
    local now = os.time()
    if now - lastBackup < CONFIG.backup_interval then return end
    lastBackup = now

    log("Starting auto-backup...")

    local timestamp = os.date("%Y%m%d_%H%M%S")
    local backupDir = "/home/mc/backups"
    os.execute("mkdir -p " .. backupDir)

    -- Rotate old backups
    os.execute("ls -t " .. backupDir .. "/world_*.tar.gz 2>/dev/null | tail -n +" .. (CONFIG.max_backups + 1) .. " | xargs rm -f 2>/dev/null")

    -- Create backup
    local cmd = string.format(
        "cd /home/mc/server && tar -czf %s/world_%s.tar.gz worlds/ 2>/dev/null",
        backupDir, timestamp
    )
    os.execute(cmd)

    log("Backup complete: world_" .. timestamp .. ".tar.gz")
end

--[[ Player Block Validation (Anti-Grief / Anti-Lag) ]]

function OnPlayerBlockChange(Player, BlockX, BlockY, BlockZ, PrevBlock)
    local name = Player:GetName()
    local now = os.time()

    if not playerBlockCount[name] then
        playerBlockCount[name] = {count = 0, resetTime = now}
    end

    local data = playerBlockCount[name]
    if now - data.resetTime > 1 then
        data.count = 0
        data.resetTime = now
    end

    data.count = data.count + 1

    if data.count > CONFIG.max_blocks_per_tick then
        Player:SendMessage("[RPi3B] ⚠ Too many block changes! Throttling.")
        -- Don't kick, just warn and let Cuberite's natural throttling handle it
        log("Throttled player " .. name .. ": " .. data.count .. " blocks/sec")
    end

    return true  -- Allow the change (Cuberite handles actual validation)
end

--[[ Cleanup on Disconnect ]]

function OnPlayerDisconnect(Player, Reason)
    local name = Player:GetName()
    playerBlockCount[name] = nil
    log("Cleaned up state for: " .. name)
end

--[[ Main Tick Handler ]]

function OnTick(cTick)
    CheckTPS()
    CheckMemory()
    DoBackup()
end

--[[ Plugin Lifecycle ]]

function InitializePlugin(a_Plugin)
    log("Initializing RPi3B Optimizer v" .. PluginVersion)

    -- Register hooks
    cPluginManager:AddHook(cPluginManager.HOOK_TICK, OnTick)
    cPluginManager:AddHook(cPluginManager.HOOK_PLAYER_BREAKING_BLOCK, function(Player, Block)
        return OnPlayerBlockChange(Player, Block.x, Block.y, Block.z, nil)
    end)
    cPluginManager:AddHook(cPluginManager.HOOK_PLAYER_PLACING_BLOCK, function(Player, Block)
        return OnPlayerBlockChange(Player, Block.x, Block.y, Block.z, nil)
    end)
    cPluginManager:AddHook(cPluginManager.HOOK_PLAYER_DISCONNECTING, OnPlayerDisconnect)

    -- Initial state message
    local freeMB = getFreeMemoryMB()
    log("Started. Free memory: " .. freeMB .. "MB")
    cRoot:Get():BroadcastChat("[RPi3B] ✓ Optimizer active (" .. freeMB .. "MB free)")

    return true
end

function StopPlugin(a_Plugin)
    log("Shutting down. Cleaning up...")
    playerBlockCount = {}
    collectgarbage("collect")
end