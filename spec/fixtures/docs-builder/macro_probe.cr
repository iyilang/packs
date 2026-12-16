lib LibProbeCommand
  fun system(command : UInt8*) : Int32
end

command = "/usr/bin/python3 @PROBE_PATH@ @CASE@ @REDIRECT@"
status = LibProbeCommand.system(command.to_unsafe)
File.write("@STATUS_PATH@", status.to_s)
if status == 0
  puts "pub struct DocsBuilderProbe\nend"
else
  puts "this is invalid probe output"
end
