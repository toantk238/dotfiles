--- Copy selected (or hovered) files to the system clipboard as files,
--- so they can be pasted into Slack, browsers, file managers, etc.

local get_paths = ya.sync(function()
	local paths = {}
	-- `selected` yields File objects in newer yazi and Urls in older ones
	for _, item in pairs(cx.active.selected) do
		local ok, url = pcall(function() return item.url end)
		paths[#paths + 1] = tostring(ok and url or item)
	end
	if #paths == 0 and cx.active.current.hovered then
		paths[1] = tostring(cx.active.current.hovered.url)
	end
	return paths
end)

local function uri_encode(path)
	return "file://" .. path:gsub("[^%w%-%._~/]", function(c) return string.format("%%%02X", string.byte(c)) end)
end

local function notify(msg, level)
	ya.notify { title = "Copy files", content = msg, timeout = 3, level = level or "info" }
end

local function run(cmd, args, input)
	-- wl-copy/xclip fork a daemon that serves the clipboard and inherits our pipes,
	-- so only stdin is piped: waiting on a piped stdout/stderr would never end.
	local child, err = Command(cmd):arg(args):stdin(Command.PIPED):stdout(Command.NULL):stderr(Command.NULL):spawn()
	if not child then
		return false, tostring(err)
	end
	child:write_all(input)
	child:flush()
	local status, werr = child:wait()
	if not status then
		return false, tostring(werr)
	end
	return status.success, cmd .. " exited with code " .. tostring(status.code)
end

return {
	entry = function()
		local paths = get_paths()
		if #paths == 0 then
			return notify("Nothing to copy", "warn")
		end

		local ok, err
		if ya.target_os() == "macos" then
			local items = {}
			for i, p in ipairs(paths) do
				items[i] = string.format('POSIX file "%s"', p:gsub('\\', '\\\\'):gsub('"', '\\"'))
			end
			ok, err = run("osascript", { "-e", "set the clipboard to {" .. table.concat(items, ", ") .. "}" }, "")
		else
			local uris = {}
			for i, p in ipairs(paths) do
				uris[i] = uri_encode(p)
			end
			local list = table.concat(uris, "\r\n") .. "\r\n"
			if os.getenv("WAYLAND_DISPLAY") then
				ok, err = run("wl-copy", { "--type", "text/uri-list" }, list)
			else
				ok, err = run("xclip", { "-selection", "clipboard", "-t", "text/uri-list" }, list)
			end
		end

		if ok then
			notify(string.format("Copied %d file(s) to clipboard", #paths))
		else
			notify("Failed: " .. tostring(err), "error")
		end
	end,
}
