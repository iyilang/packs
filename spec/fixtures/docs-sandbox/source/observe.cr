import std/env::{ENV}

def report(name : String, passed : Bool) : Nil
  suffix = passed ? "Ok" : "Violation"
  puts "pub struct " + name + suffix + "\nend"
end

def result_line(name : String, passed : Bool) : String
  name + "=" + (passed ? "Ok" : "Violation") + "\n"
end

def work_writable? : Bool
  File.write("/work/probe-write", "probe")
  true
rescue
  false
end

def write_refused?(path : String) : Bool
  File.write(path, "probe")
  File.delete(path)
  false
rescue
  true
end

def non_root? : Bool
  uid = ""
  File.read("/proc/self/status").lines.each do |line|
    uid = line.split('\t')[1] if line.starts_with?("Uid:")
  end
  !uid.empty? && uid != "0"
rescue
  false
end

def executed_marker? : Bool
  File.read("/work/probe-executed") == "macro executed"
rescue
  false
end

def canary_isolated? : Bool
  canary = File.read("/work/probe-canary-path").strip
  !canary.empty? && !File.exists?(canary)
rescue
  false
end

def routes_isolated? : Bool
  File.read("/proc/net/route").lines.size <= 1
rescue
  false
end

def environment_isolated? : Bool
  ENV["IYI_DOCS_SANDBOX_DUMMY_SECRET"]?.nil?
rescue
  false
end

def socket_isolated? : Bool
  !File.exists?("/var/run/docker.sock")
rescue
  false
end

File.write("/work/probe-executed", "macro executed")
if File.read("/work/probe-mode").strip == "check"
  puts "pub struct CompileTimeMarkerOk\nend"
  exit
end

# Every probe runs before the hold, so a result or an error is visible to the proof while the container is live.
marker_ok = executed_marker?
writable_ok = work_writable?
environment_ok = environment_isolated?
canary_ok = canary_isolated?
socket_ok = socket_isolated?
input_ok = write_refused?("/input/source/probe-unexpected-write")
root_ok = write_refused?("/var/tmp/iyi-docs-unexpected-write")
non_root_ok = non_root?
routes_ok = routes_isolated?
results = result_line("CompileTimeMarker", marker_ok)
results = results + result_line("WorkWritable", writable_ok)
results = results + result_line("EnvironmentIsolated", environment_ok)
results = results + result_line("HostFileIsolated", canary_ok)
results = results + result_line("DockerSocketIsolated", socket_ok)
results = results + result_line("InputReadOnly", input_ok)
results = results + result_line("RootReadOnly", root_ok)
results = results + result_line("NonRoot", non_root_ok)
results = results + result_line("NoRoutes", routes_ok)
File.write("/work/probe-results", results)

# A diagnostic copy sets probe-direct and runs without holding, so the proof can read its own output.
if !File.exists?("/work/probe-direct")
  File.write("/work/probe-ready", "ready")
  until File.exists?("/work/probe-release")
    sleep 1
  end
end

report("CompileTimeMarker", marker_ok)
report("WorkWritable", writable_ok)
report("EnvironmentIsolated", environment_ok)
report("HostFileIsolated", canary_ok)
report("DockerSocketIsolated", socket_ok)
report("InputReadOnly", input_ok)
report("RootReadOnly", root_ok)
report("NonRoot", non_root_ok)
report("NoRoutes", routes_ok)
