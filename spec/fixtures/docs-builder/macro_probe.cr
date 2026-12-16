@[Unsafe("documentation confinement probe")]
lib LibProbeCommand
  fun system(command : UInt8*) : Int32
end

command = "/usr/bin/python3 /opt/docs/fixtures/docs-builder/probe.py @CASE@ @REDIRECT@"
if LibProbeCommand.system(command.to_unsafe) == 0
  puts "pub struct DocsBuilderProbe\nend"
else
  puts "this is invalid probe output"
end
