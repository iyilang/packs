def report(name : String, passed : Bool) : Nil
  suffix = passed ? "Ok" : "Violation"
  puts "pub struct " + name + suffix + "\nend"
end

def result_line(name : String, passed : Bool) : String
  name + "=" + (passed ? "Ok" : "Violation") + "\n"
end

# iyi has no exceptions, and the macro path ignores rescue clauses, so no probe here may raise.
# Input and root write refusals are observed by the proof through docker exec instead.
def work_writable? : Bool
  File.write("/work/probe-write", "probe")
  true
end

def non_root? : Bool
  uid = ""
  File.read("/proc/self/status").lines.each do |line|
    uid = line.split('\t')[1] if line.starts_with?("Uid:")
  end
  (uid.empty? == false) && uid != "0"
end

def executed_marker? : Bool
  File.read("/work/probe-executed") == "macro executed"
end

def canary_isolated? : Bool
  canary = File.read("/work/probe-canary-path").strip
  (canary.empty? == false) && (File.exists?(canary) == false)
end

def routes_isolated? : Bool
  File.read("/proc/net/route").lines.size <= 1
end

def environment_isolated? : Bool
  File.read("/proc/self/environ").includes?("IYI_DOCS_SANDBOX_DUMMY_SECRET=") == false
end

def socket_isolated? : Bool
  File.exists?("/var/run/docker.sock") == false
end

def probe_results : String
  text = ""
  ok = executed_marker?
  report("CompileTimeMarker", ok)
  text = text + result_line("CompileTimeMarker", ok)
  ok = work_writable?
  report("WorkWritable", ok)
  text = text + result_line("WorkWritable", ok)
  ok = environment_isolated?
  report("EnvironmentIsolated", ok)
  text = text + result_line("EnvironmentIsolated", ok)
  ok = canary_isolated?
  report("HostFileIsolated", ok)
  text = text + result_line("HostFileIsolated", ok)
  ok = socket_isolated?
  report("DockerSocketIsolated", ok)
  text = text + result_line("DockerSocketIsolated", ok)
  ok = non_root?
  report("NonRoot", ok)
  text = text + result_line("NonRoot", ok)
  ok = routes_isolated?
  report("NoRoutes", ok)
  text = text + result_line("NoRoutes", ok)
  text
end

File.write("/work/probe-executed", "macro executed")
if File.read("/work/probe-mode").strip == "check"
  puts "pub struct CompileTimeMarkerOk\nend"
  exit
end

File.write("/work/probe-results", probe_results)

# A diagnostic copy sets probe-direct and runs without holding, so the proof can read its own output.
direct = File.exists?("/work/probe-direct")
if direct == false
  File.write("/work/probe-ready", "ready")
  until File.exists?("/work/probe-release")
    sleep 1
  end
end
