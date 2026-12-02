"""Generate an isolated, virtual MQTT device SDK without runtime state or secrets."""

import io
import json
import threading
import zipfile

SCRIPT = r"""
import argparse,time,uuid,re
import paho.mqtt.client as mqtt
parser=argparse.ArgumentParser(description='Virtual DeviceSpec MQTT simulator; no physical effects')
parser.add_argument('--host',default='127.0.0.1');parser.add_argument('--port',type=int,default=21885)
parser.add_argument('--device',default='sdk-device');args=parser.parse_args()
if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',args.device):raise ValueError('Invalid device ID')
prefix='device-agent/'+PRODUCT+'/device/'+args.device
state={}
for key,field in SPEC['properties'].items():
 state[key]=field.get('defaultValue',field.get('enum',[None])[0] if field.get('enum') else {'string':'','enum':'','int':0,'float':0.0,'bool':False,'json':{},'array':[]}[field['type']])
client=mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,client_id='virtual-sdk-'+uuid.uuid4().hex[:12])
client.will_set(prefix+'/in',json.dumps({'status':'offline'}),qos=1,retain=True)
def connected(c,u,flags,reason,properties):
 if not reason.is_failure:
  c.subscribe(prefix+'/commands',qos=1)
  c.publish(prefix+'/in',json.dumps({'status':'online','virtual':True}),qos=1,retain=True)
def received(c,u,message):
 try:
  if len(message.payload)>32768:return
  command=json.loads(message.payload)
  if not isinstance(command,dict) or not isinstance(command.get('requestId'),str):return
  inputs=command.get('input',{});definition=SPEC['commands'].get(command.get('action'))
  fields=definition['parameters'] if definition else {}
  valid=definition is not None and isinstance(inputs,dict) and not set(inputs)-set(fields)
  if valid:
   for key,field in fields.items():
    if key not in inputs:
     if field.get('required'):valid=False
     continue
    value=inputs[key];kind=field['type']
    accepted={'string':isinstance(value,str),'enum':isinstance(value,str),'int':type(value) is int,'float':type(value) in (int,float),'bool':type(value) is bool,'json':True,'array':isinstance(value,list)}[kind]
    if not accepted or ('enum' in field and value not in field['enum']):valid=False
  code=0 if valid else 1
  if code==0:state.update({key:value for key,value in inputs.items() if key in SPEC['properties']})
  c.publish(prefix+'/responses',json.dumps({'requestId':command['requestId'],'code':code,'state':state,'virtual':True}),qos=1)
 except (ValueError,KeyError,TypeError):return
client.on_connect=connected;client.on_message=received
client.connect(args.host,args.port);client.loop_start()
try:
 while True:
  client.publish('v1/'+PRODUCT+'/'+args.device+'/telemetry',json.dumps({'id':uuid.uuid4().hex,'payload':state}),qos=1)
  time.sleep(5)
except KeyboardInterrupt:pass
finally:
 client.publish(prefix+'/in',json.dumps({'status':'offline'}),qos=1,retain=True).wait_for_publish(timeout=3)
 client.disconnect();client.loop_stop()
"""


NODE_SCRIPT = r"""
import fs from 'node:fs';
import crypto from 'node:crypto';
import mqtt from 'mqtt';
const SPEC = JSON.parse(fs.readFileSync(new URL('./device-spec.json',import.meta.url),'utf8'));
const args={host:'127.0.0.1',port:'21885',device:'sdk-device'};
for(let index=2;index<process.argv.length;index+=2){const key=process.argv[index].slice(2);if(!Object.hasOwn(args,key)||!process.argv[index+1])throw Error('Expected --host, --port or --device');args[key]=process.argv[index+1];}
if(!/^[A-Za-z0-9_-]{1,128}$/.test(args.device)||!Number.isInteger(Number(args.port))||Number(args.port)<1||Number(args.port)>65535)throw Error('Invalid device or port');
const prefix=`device-agent/${PRODUCT}/device/${args.device}`;
const state={};
for(const [key,field] of Object.entries(SPEC.properties))state[key]=Object.hasOwn(field,'defaultValue')?field.defaultValue:field.enum?.[0]??({string:'',enum:'',int:0,float:0,bool:false,json:{},array:[]}[field.type]);
const client=mqtt.connect({host:args.host,port:Number(args.port),protocol:'mqtt',clientId:'virtual-sdk-'+crypto.randomUUID(),reconnectPeriod:1000,will:{topic:prefix+'/in',payload:JSON.stringify({status:'offline',virtual:true}),qos:1,retain:true}});
const matches=(field,value)=>({string:typeof value==='string',enum:typeof value==='string',int:Number.isInteger(value),float:typeof value==='number'&&Number.isFinite(value),bool:typeof value==='boolean',json:true,array:Array.isArray(value)}[field.type])&&(!field.enum||field.enum.some(item=>item===value));
client.on('connect',()=>{client.subscribe(prefix+'/commands',{qos:1});client.publish(prefix+'/in',JSON.stringify({status:'online',virtual:true}),{qos:1,retain:true});});
client.on('error',()=>{});
client.on('message',(_topic,body)=>{
 try{
  if(body.length>32768)return;
  const command=JSON.parse(body.toString());
  if(typeof command.requestId!=='string'||command.requestId.length>128)return;
  const definition=SPEC.commands[command.action];const input=command.input??{};const fields=definition?.parameters??{};
  const valid=Boolean(definition)&&input!==null&&!Array.isArray(input)&&typeof input==='object'&&Object.keys(input).every(key=>Object.hasOwn(fields,key)&&matches(fields[key],input[key]))&&Object.entries(fields).every(([key,field])=>!field.required||Object.hasOwn(input,key));
  if(valid)for(const [key,value] of Object.entries(input))if(Object.hasOwn(SPEC.properties,key))state[key]=value;
  client.publish(prefix+'/responses',JSON.stringify({requestId:command.requestId,code:valid?0:1,state,virtual:true}),{qos:1});
 }catch{}
});
const telemetry=()=>client.publish(`v1/${PRODUCT}/${args.device}/telemetry`,JSON.stringify({id:crypto.randomUUID(),payload:state}),{qos:1});
client.once('connect',telemetry);const timer=setInterval(telemetry,5000);
let stopping=false;
const stop=()=>{if(stopping)return;stopping=true;clearInterval(timer);client.publish(prefix+'/in',JSON.stringify({status:'offline',virtual:true}),{qos:1,retain:true},()=>client.end(false,()=>process.exit(0)));setTimeout(()=>process.exit(0),3000).unref();};
process.on('SIGINT',stop);process.on('SIGTERM',stop);
"""

C_SCRIPT = r"""
/* Virtual DeviceSpec simulator. No physical hardware effects. */
#include <cjson/cJSON.h>
#include <mosquitto.h>
#include <math.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
static const char *PRODUCT = __PRODUCT__;
static cJSON *spec, *state;
static char prefix[512], responses[540], telemetry_topic[540];
static pthread_mutex_t mutex = PTHREAD_MUTEX_INITIALIZER;
static volatile sig_atomic_t running = 1;
static void stop(int signal_number) {(void)signal_number;running=0;}
static int valid_segment(const char *value) {
 size_t size=strlen(value);if(size<1||size>128)return 0;
 for(size_t i=0;i<size;i++)if(!((value[i]>='a'&&value[i]<='z')||(value[i]>='A'&&value[i]<='Z')||(value[i]>='0'&&value[i]<='9')||value[i]=='_'||value[i]=='-'))return 0;
 return 1;
}
static void publish_json(struct mosquitto *client,const char *topic,cJSON *value,int retain) {
 char *body=cJSON_PrintUnformatted(value);if(body){mosquitto_publish(client,NULL,topic,(int)strlen(body),body,1,retain);free(body);}
}
static int matches(cJSON *field,cJSON *value) {
 cJSON *type=cJSON_GetObjectItemCaseSensitive(field,"type");if(!cJSON_IsString(type))return 0;
 const char *kind=type->valuestring;
 int valid=(!strcmp(kind,"string")||!strcmp(kind,"enum"))?cJSON_IsString(value):!strcmp(kind,"bool")?cJSON_IsBool(value):!strcmp(kind,"int")?(cJSON_IsNumber(value)&&isfinite(value->valuedouble)&&floor(value->valuedouble)==value->valuedouble):!strcmp(kind,"float")?(cJSON_IsNumber(value)&&isfinite(value->valuedouble)):!strcmp(kind,"array")?cJSON_IsArray(value):!strcmp(kind,"json");
 if(!valid)return 0;
 cJSON *choices=cJSON_GetObjectItemCaseSensitive(field,"enum");
 if(choices){cJSON *choice;int found=0;cJSON_ArrayForEach(choice,choices)if(cJSON_Compare(choice,value,1))found=1;if(!found)return 0;}
 return 1;
}
static void connected(struct mosquitto *client,void *userdata,int result) {
 (void)userdata;if(result)return;
 char topic[540];snprintf(topic,sizeof(topic),"%s/commands",prefix);mosquitto_subscribe(client,NULL,topic,1);
 snprintf(topic,sizeof(topic),"%s/in",prefix);
 cJSON *online=cJSON_CreateObject();cJSON_AddStringToObject(online,"status","online");cJSON_AddBoolToObject(online,"virtual",1);publish_json(client,topic,online,1);cJSON_Delete(online);
}
static void received(struct mosquitto *client,void *userdata,const struct mosquitto_message *message) {
 (void)userdata;if(message->payloadlen<=0||message->payloadlen>32768)return;
 char *raw=malloc((size_t)message->payloadlen+1);if(!raw)return;memcpy(raw,message->payload,(size_t)message->payloadlen);raw[message->payloadlen]=0;
 cJSON *command=cJSON_Parse(raw);free(raw);if(!cJSON_IsObject(command)){cJSON_Delete(command);return;}
 cJSON *id=cJSON_GetObjectItemCaseSensitive(command,"requestId"),*action=cJSON_GetObjectItemCaseSensitive(command,"action"),*input=cJSON_GetObjectItemCaseSensitive(command,"input");
 if(!cJSON_IsString(id)||strlen(id->valuestring)>128){cJSON_Delete(command);return;}
 cJSON *definition=cJSON_IsString(action)?cJSON_GetObjectItemCaseSensitive(cJSON_GetObjectItemCaseSensitive(spec,"commands"),action->valuestring):NULL;
 cJSON *fields=definition?cJSON_GetObjectItemCaseSensitive(definition,"parameters"):NULL;
 cJSON *empty=NULL;if(!input){empty=cJSON_CreateObject();input=empty;}
 int valid=cJSON_IsObject(definition)&&cJSON_IsObject(input);cJSON *item;
 if(valid){cJSON_ArrayForEach(item,input){cJSON *field=cJSON_GetObjectItemCaseSensitive(fields,item->string);if(!field||!matches(field,item))valid=0;}
 cJSON_ArrayForEach(item,fields){if(cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(item,"required"))&&!cJSON_HasObjectItem(input,item->string))valid=0;}}
 pthread_mutex_lock(&mutex);
 if(valid){cJSON_ArrayForEach(item,input)if(cJSON_HasObjectItem(cJSON_GetObjectItemCaseSensitive(spec,"properties"),item->string)){cJSON_DeleteItemFromObjectCaseSensitive(state,item->string);cJSON_AddItemToObject(state,item->string,cJSON_Duplicate(item,1));}}
 cJSON *reply=cJSON_CreateObject();cJSON_AddStringToObject(reply,"requestId",id->valuestring);cJSON_AddNumberToObject(reply,"code",valid?0:1);cJSON_AddBoolToObject(reply,"virtual",1);cJSON_AddItemToObject(reply,"state",cJSON_Duplicate(state,1));
 pthread_mutex_unlock(&mutex);publish_json(client,responses,reply,0);cJSON_Delete(reply);cJSON_Delete(empty);cJSON_Delete(command);
}
int main(int argc,char **argv) {
 const char *host=argc>1?argv[1]:"127.0.0.1",*device=argc>3?argv[3]:"sdk-device";int port=argc>2?atoi(argv[2]):21885;
 if(!valid_segment(device)||port<1||port>65535)return 2;
 FILE *file=fopen("device-spec.json","rb");if(!file)return 3;fseek(file,0,SEEK_END);long size=ftell(file);rewind(file);if(size<1||size>1048576){fclose(file);return 3;}
 char *raw=calloc((size_t)size+1,1);if(!raw){fclose(file);return 3;}if(fread(raw,1,(size_t)size,file)!=(size_t)size){free(raw);fclose(file);return 3;}fclose(file);spec=cJSON_Parse(raw);free(raw);if(!spec)return 3;
 state=cJSON_CreateObject();cJSON *field;
 cJSON_ArrayForEach(field,cJSON_GetObjectItemCaseSensitive(spec,"properties")){
  cJSON *value=cJSON_GetObjectItemCaseSensitive(field,"defaultValue"),*choices=cJSON_GetObjectItemCaseSensitive(field,"enum"),*type=cJSON_GetObjectItemCaseSensitive(field,"type");
  if(!value&&cJSON_IsArray(choices))value=cJSON_GetArrayItem(choices,0);
  cJSON *initial=value?cJSON_Duplicate(value,1):cJSON_IsString(type)&&(!strcmp(type->valuestring,"int")||!strcmp(type->valuestring,"float"))?cJSON_CreateNumber(0):cJSON_IsString(type)&&!strcmp(type->valuestring,"bool")?cJSON_CreateBool(0):cJSON_IsString(type)&&!strcmp(type->valuestring,"array")?cJSON_CreateArray():cJSON_IsString(type)&&!strcmp(type->valuestring,"json")?cJSON_CreateObject():cJSON_CreateString("");
  cJSON_AddItemToObject(state,field->string,initial);
 }
 snprintf(prefix,sizeof(prefix),"device-agent/%s/device/%s",PRODUCT,device);snprintf(responses,sizeof(responses),"%s/responses",prefix);snprintf(telemetry_topic,sizeof(telemetry_topic),"v1/%s/%s/telemetry",PRODUCT,device);
 mosquitto_lib_init();struct mosquitto *client=mosquitto_new(NULL,1,NULL);if(!client)return 4;
 mosquitto_connect_callback_set(client,connected);mosquitto_message_callback_set(client,received);mosquitto_reconnect_delay_set(client,1,5,1);
 char topic[540];snprintf(topic,sizeof(topic),"%s/in",prefix);const char *offline="{\"status\":\"offline\",\"virtual\":true}";mosquitto_will_set(client,topic,(int)strlen(offline),offline,1,1);
 if(mosquitto_connect_async(client,host,port,30)!=MOSQ_ERR_SUCCESS)return 4;mosquitto_loop_start(client);signal(SIGINT,stop);signal(SIGTERM,stop);
 unsigned counter=0;time_t next=0;
 while(running){time_t now=time(NULL);if(now>=next&&mosquitto_socket(client)>=0){cJSON *packet=cJSON_CreateObject();char id[100];snprintf(id,sizeof(id),"%ld-%u",(long)now,++counter);cJSON_AddStringToObject(packet,"id",id);pthread_mutex_lock(&mutex);cJSON_AddItemToObject(packet,"payload",cJSON_Duplicate(state,1));pthread_mutex_unlock(&mutex);publish_json(client,telemetry_topic,packet,0);cJSON_Delete(packet);next=now+5;}usleep(100000);}
 mosquitto_publish(client,NULL,topic,(int)strlen(offline),offline,1,1);usleep(200000);mosquitto_disconnect(client);mosquitto_loop_stop(client,0);mosquitto_destroy(client);mosquitto_lib_cleanup();cJSON_Delete(state);cJSON_Delete(spec);pthread_mutex_destroy(&mutex);return 0;
}
"""

CMAKE = """cmake_minimum_required(VERSION 3.16)
project(virtual_device C)
set(CMAKE_C_STANDARD 11)
find_package(PkgConfig REQUIRED)
pkg_check_modules(MOSQUITTO REQUIRED IMPORTED_TARGET libmosquitto)
pkg_check_modules(CJSON REQUIRED IMPORTED_TARGET libcjson)
find_package(Threads REQUIRED)
add_executable(device device.c)
target_link_libraries(device PRIVATE PkgConfig::MOSQUITTO PkgConfig::CJSON Threads::Threads)
if(UNIX)
  target_link_libraries(device PRIVATE m)
endif()
"""

_SDK_CACHE = {}
_SDK_CACHE_LOCK = threading.Lock()


def generate_sdk(pid, spec, language="python"):
    import hashlib
    import re
    import time

    from device_agent.device_service import ServiceError

    if language not in ("python", "nodejs", "bun", "c"):
        raise ServiceError("UNSUPPORTED_SDK_LANGUAGE", "Choose python, nodejs, bun or c")
    if not isinstance(pid, str) or not re.fullmatch("[A-Za-z0-9_-]{1,128}", pid):
        raise ServiceError("INVALID_ID", "Invalid product identifier")
    serialized = json.dumps(spec, ensure_ascii=False, sort_keys=True, allow_nan=False)
    identity = hashlib.sha256(json.dumps([pid, language, serialized]).encode()).hexdigest()
    now = time.monotonic()
    with _SDK_CACHE_LOCK:
        cached = _SDK_CACHE.get(identity)
        if cached and cached[0] > now:
            return cached[1]
        for key, (expiry, _) in list(_SDK_CACHE.items()):
            if expiry <= now:
                del _SDK_CACHE[key]
    readme = (
        "# Virtual device SDK: "
        + pid
        + " ("
        + language
        + ")\n\nTelemetry every 5 seconds; correlated QoS 1 virtual receipts. No physical hardware effects.\nNo runtime account data or credentials are included. DeviceSpec is a local sidecar file.\n\n"
    )
    if language == "python":
        script = (
            "import json\nPRODUCT="
            + repr(pid)
            + "\nSPEC=json.loads("
            + repr(serialized)
            + ")\n"
            + SCRIPT
        )
        files = {"device.py": script, "requirements.txt": "paho-mqtt==2.1.0\n"}
        readme += "Python 3.11+. Install: python -m pip install -r requirements.txt\nRun: python device.py --host 127.0.0.1 --port 21885 --device sdk-device\n"
    elif language in ("nodejs", "bun"):
        script = "const PRODUCT=" + json.dumps(pid) + ";\n" + NODE_SCRIPT
        command = "node" if language == "nodejs" else "bun"
        package = {
            "name": "virtual-device-sdk",
            "private": True,
            "type": "module",
            "scripts": {"start": command + " device.mjs"},
            "dependencies": {"mqtt": "5.10.4"},
        }
        files = {"device.mjs": script, "package.json": json.dumps(package, indent=2) + "\n"}
        readme += (
            "Node.js 22+ or Bun 1.3+. Install: "
            + ("npm install" if language == "nodejs" else "bun install")
            + "\nRun: "
            + command
            + " device.mjs --host 127.0.0.1 --port 21885 --device sdk-device\n"
        )
    else:
        files = {
            "device.c": C_SCRIPT.replace("__PRODUCT__", json.dumps(pid)),
            "CMakeLists.txt": CMAKE,
        }
        readme += "C11, CMake, pkg-config, libmosquitto and cJSON required.\nmacOS: brew install mosquitto cjson pkgconf\nDebian/Ubuntu: apt install build-essential cmake pkg-config libmosquitto-dev libcjson-dev\nBuild: cmake -S . -B build && cmake --build build\nRun from this directory: ./build/device 127.0.0.1 21885 sdk-device\n"
    files["README.md"] = readme
    files["device-spec.json"] = json.dumps(spec, ensure_ascii=False, indent=2) + "\n"
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    result = output.getvalue()
    with _SDK_CACHE_LOCK:
        if len(_SDK_CACHE) >= 64:
            del _SDK_CACHE[next(iter(_SDK_CACHE))]
        _SDK_CACHE[identity] = (now + 86400, result)
    return result
