# Writes the fixed addresses of vps1, vps2, vps3 and mon into /etc/hosts on every VM.
# The fixed addresses come from /etc/netplan/60-static.yaml (DHCP stays on only so multipass can find the VMs).
$fixed = [ordered]@{ vps1 = '10.97.0.126'; vps2 = '10.97.0.202'; vps3 = '10.97.0.164'; mon = '10.97.0.215' }
$block = ($fixed.Keys | ForEach-Object { "$($fixed[$_]) $_" }) -join "`n"
foreach ($vm in $fixed.Keys) {
  $script = "sed -i '/# hotel hosts begin/,/# hotel hosts end/d' /etc/hosts; printf '# hotel hosts begin\n$block\n# hotel hosts end\n' >> /etc/hosts"
  multipass exec $vm -- sudo sh -c $script
  Write-Output "${vm}: hosts updated"
}
