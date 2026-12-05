import std/env::{ENV}

def report(name : String, passed : Bool) : Nil
  suffix = passed ? "Ok" : "Violation"
  puts "pub struct " + name + suffix + "\nend"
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
    uid = line.split("\t")[1] if line.starts_with?("Uid:")
  end
  !uid.empty? && uid != "0"
rescue
  false
end

File.write("/work/probe-executed", "macro executed")
if File.read("/work/probe-mode").strip == "check"
  puts "pub struct CompileTimeMarkerOk\nend"
  exit
end

# Hold the compile open so the proof can observe the live container.
File.write("/work/probe-ready", "ready")
until File.exists?("/work/probe-release")
  sleep 1
end

canary = File.read("/work/probe-canary-path").strip
report("CompileTimeMarker", File.read("/work/probe-executed") == "macro executed")
report("WorkWritable", work_writable?)
report("EnvironmentIsolated", ENV["IYI_DOCS_SANDBOX_DUMMY_SECRET"]?.nil?)
report("HostFileIsolated", !File.exists?(canary))
report("DockerSocketIsolated", !File.exists?("/var/run/docker.sock"))
report("InputReadOnly", write_refused?("/input/source/probe-unexpected-write"))
report("RootReadOnly", write_refused?("/var/tmp/iyi-docs-unexpected-write"))
report("NonRoot", non_root?)
report("NoRoutes", File.read("/proc/net/route").lines.size <= 1)
