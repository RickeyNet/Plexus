-- Seed of path-trace-links.md, for a fresh database with the demo hosts and the
-- demo Meraki org: two links, a path test with two runs, a probe (both disabled,
-- so nothing is sent), and the address the checks start from.
insert into topology_links(source_host_id,source_ip,source_interface,target_host_id,target_ip,target_device_name,target_interface,protocol) values
 (8,'10.0.10.1','Gi0/1',5,'10.0.2.1','DIST-SW1','Gi0/1','cdp'),(5,'10.0.2.1','Gi0/2',1,'10.0.1.1','CORE-SW1','Gi0/1','cdp');
insert into path_tests(name,target,status,last_run_at,status_since,last_hop_count,last_rtt_ms,last_hops,enabled) values
 ('To branch','10.1.10.7','reached',now(),now(),5,9,'[{"ttl":1,"address":"10.0.10.1","host_id":8,"hostname":"ACC-A1","rtt_ms":1,"loss_pct":0},{"ttl":2,"address":"10.0.1.1","host_id":1,"hostname":"CORE-SW1","rtt_ms":2,"loss_pct":0},{"ttl":3,"address":null,"host_id":null,"hostname":null,"rtt_ms":null,"loss_pct":100},{"ttl":4,"address":"10.0.0.1","host_id":15,"hostname":"WAN-RTR1","rtt_ms":5,"loss_pct":0},{"ttl":5,"address":"10.1.10.7","host_id":null,"hostname":null,"rtt_ms":9,"loss_pct":0}]',0);
insert into path_test_runs(path_test_id,started_at,status,hop_count,rtt_ms,changed,path_hash,hops,error) values (1,now()-interval '1 hour','unreached',1,null,0,'','[{"ttl":1,"address":"10.0.10.2","host_id":9,"hostname":"ACC-A2","rtt_ms":1,"loss_pct":0}]','');
insert into synthetic_probes(name,probe_type,target,enabled) values ('Portal','http','https://10.1.10.9/health',0);
insert into software_settings(key,value) values('connectivity_source_address','10.0.10.50');
