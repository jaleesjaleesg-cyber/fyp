// Product-owned bounded tool formatters/parsers. The XML format is adapted from
// Qwen/Qwen3-Coder-Next tokenizer_config.json; the JSON format from the Qwen3
// chat template embedded in the Qwen3 GGUF files (see vendor/model-templates/).
// Parsing creates proposals only. No execution, file access or permissions here.
#pragma once
#include "json.hpp"
#include <algorithm>
#include <regex>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>
namespace fyp_tools {
using json=nlohmann::ordered_json;
// Python json.dumps/Jinja tojson spacing; ordered_json keeps request key order.
inline std::string pyjson(const json &v){
    if(v.is_object()){std::string out="{";for(auto it=v.begin();it!=v.end();++it)out+=(it==v.begin()?"":", ")+json(it.key()).dump()+": "+pyjson(it.value());return out+"}";}
    if(v.is_array()){std::string out="[";for(size_t i=0;i<v.size();++i)out+=(i?", ":"")+pyjson(v[i]);return out+"]";}
    return v.dump();
}
inline std::string text(const json &v){return v.is_string()?v.get<std::string>():pyjson(v);}
// Jinja trim = Python str.strip(): ASCII and Unicode whitespace code points.
inline std::string trim(const std::string &s){
    static const std::vector<std::string> spaces={" ","\t","\n","\v","\f","\r","\x1c","\x1d","\x1e","\x1f","\xc2\x85","\xc2\xa0","\xe1\x9a\x80",
        "\xe2\x80\x80","\xe2\x80\x81","\xe2\x80\x82","\xe2\x80\x83","\xe2\x80\x84","\xe2\x80\x85","\xe2\x80\x86","\xe2\x80\x87","\xe2\x80\x88","\xe2\x80\x89","\xe2\x80\x8a",
        "\xe2\x80\xa8","\xe2\x80\xa9","\xe2\x80\xaf","\xe2\x81\x9f","\xe3\x80\x80"};
    size_t b=0,e=s.size();bool more=true;
    while(more){more=false;for(const auto &w:spaces)if(e-b>=w.size() && s.compare(b,w.size(),w)==0){b+=w.size();more=true;break;}}
    more=true;while(more){more=false;for(const auto &w:spaces)if(e-b>=w.size() && s.compare(e-w.size(),w.size(),w)==0){e-=w.size();more=true;break;}}
    return s.substr(b,e-b);
}
inline std::string ctrim(const std::string &s){auto b=s.find_first_not_of(" \t\n\v\f\r");if(b==std::string::npos)return "";return s.substr(b,s.find_last_not_of(" \t\n\v\f\r")-b+1);}
// Prompt text is ordered segments. Only trusted scaffolding may produce control
// tokens; message, tool-result and declaration text is tokenized literally.
struct Segment{std::string text;bool trusted;};
using Segments=std::vector<Segment>;
inline void add(Segments &out,const std::string &v,bool trusted){if(v.empty())return;if(!out.empty() && out.back().trusted==trusted)out.back().text+=v;else out.push_back({v,trusted});}
inline std::string joined(const Segments &segments){std::string out;for(const auto &s:segments)out+=s.text;return out;}
struct Piece{std::string text;bool control;};
// Control-token text is honoured only inside trusted segments. Plain text from
// adjacent segments is joined so ordinary tokenization matches whole-prompt
// tokenization; untrusted bytes never become a control token.
inline std::vector<Piece> pieces(const Segments &segments,const std::vector<std::string> &controls){
    std::vector<Piece> out;auto plain=[&](const std::string &v){if(v.empty())return;if(!out.empty() && !out.back().control)out.back().text+=v;else out.push_back({v,false});};
    for(const auto &s:segments){
        if(!s.trusted){plain(s.text);continue;}
        size_t pos=0;
        while(pos<s.text.size()){
            size_t best=std::string::npos,length=0;
            for(const auto &c:controls){if(c.empty())continue;size_t f=s.text.find(c,pos);if(f!=std::string::npos && (f<best || (f==best && c.size()>length))){best=f;length=c.size();}}
            if(best==std::string::npos){plain(s.text.substr(pos));break;}
            plain(s.text.substr(pos,best-pos));out.push_back({s.text.substr(best,length),true});pos=best+length;
        }
    }return out;
}
// Recover scaffolding from a template rendered with unique sentinel contents,
// then require the real rendering to equal scaffolding + raw or trimmed content.
inline Segments split_template(const std::string &with_sentinels,const std::vector<std::string> &sentinels,const std::vector<std::string> &contents,const std::string &real){
    if(sentinels.size()!=contents.size())throw std::runtime_error("Chat template split mismatch");
    std::vector<std::string> scaffolding;size_t pos=0;
    for(const auto &sentinel:sentinels){
        for(const auto &c:contents)if(c.find(sentinel)!=std::string::npos)throw std::runtime_error("Message content collides with the template sentinel");
        size_t f=with_sentinels.find(sentinel);
        if(f==std::string::npos || f<pos || with_sentinels.find(sentinel,f+1)!=std::string::npos)throw std::runtime_error("Chat template did not keep each message exactly once");
        scaffolding.push_back(with_sentinels.substr(pos,f-pos));pos=f+sentinel.size();
    }
    scaffolding.push_back(with_sentinels.substr(pos));
    Segments out;size_t at=0;auto matches=[&](size_t where,const std::string &v){return where<=real.size() && real.size()-where>=v.size() && real.compare(where,v.size(),v)==0;};
    for(size_t i=0;i<scaffolding.size();++i){
        if(!matches(at,scaffolding[i]))throw std::runtime_error("Chat template output could not be separated from message content");
        add(out,scaffolding[i],true);at+=scaffolding[i].size();
        if(i==contents.size())break;
        std::string raw=contents[i],trimmed=ctrim(raw);bool found=false;
        for(const auto *v:{&raw,&trimmed})if(matches(at,*v) && matches(at+v->size(),scaffolding[i+1])){add(out,*v,false);at+=v->size();found=true;break;}
        if(!found)throw std::runtime_error("Chat template transformed message content unexpectedly");
    }
    if(at!=real.size())throw std::runtime_error("Chat template output could not be separated from message content");
    return out;
}
inline void name(const std::string &v){if(!std::regex_match(v,std::regex("[a-zA-Z_][a-zA-Z0-9_]{0,63}")))throw std::runtime_error("Invalid tool or parameter name");}
inline json functions(const json &tools){
    if(!tools.is_array() || tools.size()>32)throw std::runtime_error("Invalid tool declarations");
    json out=json::object();
    for(const auto &item:tools){const auto &fn=item.contains("function")?item.at("function"):item;
        std::string n=fn.at("name");name(n);if(out.contains(n))throw std::runtime_error("Duplicate tool name");out[n]=fn;
    }return out;
}
inline void extras(Segments &out,const json &item,const std::set<std::string> &handled){
    if(item.is_object())for(auto it=item.begin();it!=item.end();++it)if(!handled.count(it.key())){name(it.key());add(out,"\n<"+it.key()+">",true);add(out,text(it.value()),false);add(out,"</"+it.key()+">",true);}
}
inline std::string content(const json &m){return m.contains("content") && !m["content"].is_null()?m["content"].get<std::string>():std::string();}
// Mirrors vendor/model-templates/qwen3-coder-next.jinja with add_generation_prompt.
inline Segments format(const json &input){
    const auto &messages=input.at("messages");const auto &tools=input.at("tools");functions(tools);
    Segments out;auto T=[&](const std::string &v){add(out,v,true);};auto U=[&](const std::string &v){add(out,v,false);};
    size_t start=0;T("<|im_start|>system\n");
    if(!messages.empty() && messages[0].at("role")=="system"){U(messages[0].at("content").get<std::string>());start=1;}
    else T("You are Qwen, a helpful AI assistant that can interact with a computer to solve tasks.");
    T("\n\n# Tools\n\nYou have access to the following functions:\n\n<tools>");
    for(const auto &item:tools){const auto &fn=item.contains("function")?item.at("function"):item;
        T("\n<function>\n<name>");U(fn.at("name").get<std::string>());T("</name>");
        if(fn.contains("description")){T("\n<description>");U(trim(text(fn["description"])));T("</description>");}
        T("\n<parameters>");auto params=fn.value("parameters",json::object());
        if(params.is_object() && params.contains("properties") && params["properties"].is_object())for(auto it=params["properties"].begin();it!=params["properties"].end();++it){
            name(it.key());T("\n<parameter>\n<name>"+it.key()+"</name>");
            if(it.value().contains("type")){T("\n<type>");U(text(it.value()["type"]));T("</type>");}
            if(it.value().contains("description")){T("\n<description>");U(trim(text(it.value()["description"])));T("</description>");}
            extras(out,it.value(),{"name","type","description"});T("\n</parameter>");
        }
        extras(out,params,{"type","properties"});T("\n</parameters>");extras(out,fn,{"type","name","description","parameters"});T("\n</function>");
    }
    T("\n</tools>\n\nIf you choose to call a function ONLY reply in the following format with NO suffix:\n\n<tool_call>\n<function=example_function_name>\n<parameter=example_parameter_1>\nvalue_1\n</parameter>\n<parameter=example_parameter_2>\nThis is the value for the second parameter\nthat can span\nmultiple lines\n</parameter>\n</function>\n</tool_call>\n\n<IMPORTANT>\nReminder:\n- Function calls MUST follow the specified format: an inner <function=...></function> block must be nested within <tool_call></tool_call> XML tags\n- Required parameters MUST be specified\n- You may provide optional reasoning for your function call in natural language BEFORE the function call, but NOT after\n- If there is no function call available, answer the question like normal with your current knowledge and do not tell the user about function calls\n</IMPORTANT><|im_end|>\n");
    for(size_t i=start;i<messages.size();++i){const auto &m=messages[i];std::string role=m.at("role"),body=content(m);
        if(role=="tool"){
            // The template opens a user turn only after a non-tool item; a leading tool result has no valid rendering.
            if(i==start)throw std::runtime_error("A tool result must follow an assistant tool call");
            if(messages[i-1].at("role")!="tool")T("<|im_start|>user");
            T("\n<tool_response>\n");U(body);T("\n</tool_response>");
            if(i+1==messages.size() || messages[i+1].at("role")!="tool")T("<|im_end|>\n");
            continue;
        }
        if(role!="user" && role!="assistant" && role!="system")throw std::runtime_error("Unsupported tool conversation role");
        const json calls=role=="assistant" && m.contains("tool_calls")?m["tool_calls"]:json();
        if(!calls.is_null() && !calls.is_array())throw std::runtime_error("Invalid tool call history");
        if(calls.is_array() && !calls.empty()){
            T("<|im_start|>assistant");std::string trimmed=trim(body);if(!trimmed.empty()){T("\n");U(trimmed);T("\n");}
            for(const auto &call:calls){const auto &fn=call.contains("function")?call.at("function"):call;
                std::string n=fn.at("name");name(n);T("\n<tool_call>\n<function="+n+">\n");
                if(fn.contains("arguments")){const auto &args=fn.at("arguments");if(!args.is_object())throw std::runtime_error("Invalid tool call arguments");
                    for(auto it=args.begin();it!=args.end();++it){name(it.key());T("<parameter="+it.key()+">\n");U(text(it.value()));T("\n</parameter>\n");}}
                T("</function>\n</tool_call>");
            }T("<|im_end|>\n");continue;
        }
        T("<|im_start|>"+role+"\n");U(body);T("<|im_end|>\n");
    }T("<|im_start|>assistant\n");return out;
}
// Declared-schema subset shared by every format: known keys only, declared
// type and enum, and required keys present. The supervisor validates again.
inline void validate(const json &fn,const json &args){
    if(!args.is_object())throw std::runtime_error("Tool arguments must be an object");
    auto schema=fn.value("parameters",json::object());auto properties=schema.value("properties",json::object());
    for(auto it=args.begin();it!=args.end();++it){
        name(it.key());if(!properties.contains(it.key()))throw std::runtime_error("Unexpected or duplicate tool argument");
        const auto &p=properties[it.key()];std::string type=p.value("type",std::string("string"));const auto &v=it.value();
        bool valid=type=="string"?v.is_string():type=="integer"?v.is_number_integer():type=="number"?v.is_number():type=="boolean"?v.is_boolean():type=="object"?v.is_object():type=="array"?v.is_array():false;
        if(!valid || (p.contains("enum") && std::find(p["enum"].begin(),p["enum"].end(),v)==p["enum"].end()))throw std::runtime_error("Tool argument failed its declared type or enum");
    }
    for(const auto &key:schema.value("required",json::array()))if(!args.contains(key.get<std::string>()))throw std::runtime_error("Required tool argument missing");
}
inline json parse(const std::string &completion,const json &tools){
    auto definitions=functions(tools);json calls=json::array();
    std::regex call_re(R"(<tool_call>\s*<function=([a-zA-Z_][a-zA-Z0-9_]*)>([\s\S]*?)</function>\s*</tool_call>)");
    std::regex param_re(R"(<parameter=([a-zA-Z_][a-zA-Z0-9_]*)>\n?([\s\S]*?)\n?</parameter>)");
    size_t consumed=0;
    for(auto it=std::sregex_iterator(completion.begin(),completion.end(),call_re);it!=std::sregex_iterator();++it){
        if(calls.size()>=16)throw std::runtime_error("Too many tool proposals");
        auto match=*it;
        if(completion.substr(consumed,match.position()-consumed).find("<tool_call>")!=std::string::npos)throw std::runtime_error("Unparsed tool proposal prefix");
        std::string n=match[1],body=match[2];
        if(!definitions.contains(n))throw std::runtime_error("Model proposed an undeclared tool");
        auto properties=definitions[n].value("parameters",json::object()).value("properties",json::object());json args=json::object();size_t offset=0;
        for(auto p=std::sregex_iterator(body.begin(),body.end(),param_re);p!=std::sregex_iterator();++p){
            std::string gap=body.substr(offset,p->position()-offset);if(gap.find_first_not_of(" \n\t\r")!=std::string::npos)throw std::runtime_error("Malformed tool arguments");
            std::string key=(*p)[1],value=(*p)[2];
            if(!properties.contains(key) || args.contains(key))throw std::runtime_error("Unexpected or duplicate tool argument");
            std::string type=properties[key].value("type",std::string("string"));
            if(type=="string")args[key]=value;else args[key]=json::parse(value);
            offset=p->position()+p->length();
        }
        if(body.substr(offset).find_first_not_of(" \n\t\r")!=std::string::npos)throw std::runtime_error("Malformed tool argument tail");
        validate(definitions[n],args);
        calls.push_back({{"type","function"},{"function",{{"name",n},{"arguments",args}}}});consumed=match.position()+match.length();
    }
    if(completion.find("<tool_call>",consumed)!=std::string::npos || (!calls.empty() && completion.substr(consumed).find_first_not_of(" \n\t\r")!=std::string::npos))throw std::runtime_error("Incomplete tool proposal or trailing content");
    return calls;
}

// Mirrors the Qwen3 GGUF chat template (vendor/model-templates/qwen3.jinja) with
// add_generation_prompt; the worker adds the non-thinking prefix afterwards.
// Declarations, arguments and results are untrusted literal text.
inline void split_reasoning(const std::string &raw,std::string &content,std::string &reasoning){
    content=raw;reasoning.clear();size_t close=raw.find("</think>");if(close==std::string::npos)return;
    content=raw.substr(raw.rfind("</think>")+8);size_t b=content.find_first_not_of('\n');content=b==std::string::npos?"":content.substr(b);
    std::string before=raw.substr(0,close);size_t e=before.find_last_not_of('\n');before=e==std::string::npos?"":before.substr(0,e+1);
    size_t open=before.rfind("<think>");reasoning=open==std::string::npos?before:before.substr(open+7);
    b=reasoning.find_first_not_of('\n');reasoning=b==std::string::npos?"":reasoning.substr(b);
}
inline std::string strip_newlines(const std::string &v){size_t b=v.find_first_not_of('\n');if(b==std::string::npos)return "";return v.substr(b,v.find_last_not_of('\n')-b+1);}
inline Segments format_json(const json &input){
    const auto &messages=input.at("messages");const auto &tools=input.at("tools");functions(tools);
    Segments out;auto T=[&](const std::string &v){add(out,v,true);};auto U=[&](const std::string &v){add(out,v,false);};
    T("<|im_start|>system\n");
    if(!messages.empty() && messages[0].at("role")=="system"){U(content(messages[0]));T("\n\n");}
    T("# Tools\n\nYou may call one or more functions to assist with the user query.\n\nYou are provided with function signatures within <tools></tools> XML tags:\n<tools>");
    for(const auto &tool:tools){T("\n");U(pyjson(tool));}
    T("\n</tools>\n\nFor each function call, return a json object with function name and arguments within <tool_call></tool_call> XML tags:\n<tool_call>\n{\"name\": <function-name>, \"arguments\": <args-json-object>}\n</tool_call><|im_end|>\n");
    size_t last_query=messages.empty()?0:messages.size()-1;
    for(size_t k=messages.size();k-->0;){const auto &m=messages[k];std::string body=content(m);
        bool response=body.size()>=31 && body.rfind("<tool_response>",0)==0 && body.compare(body.size()-16,16,"</tool_response>")==0;
        if(m.at("role")=="user" && !response){last_query=k;break;}}
    for(size_t i=0;i<messages.size();++i){const auto &m=messages[i];std::string role=m.at("role"),body=content(m);
        if(role=="user" || (role=="system" && i>0)){T("<|im_start|>"+role+"\n");U(body);T("<|im_end|>\n");continue;}
        if(role=="system")continue;
        if(role=="assistant"){
            std::string text,reasoning;split_reasoning(body,text,reasoning);
            if(i>last_query && (i+1==messages.size() || !reasoning.empty())){T("<|im_start|>assistant\n<think>\n");U(strip_newlines(reasoning));T("\n</think>\n\n");
                size_t b=text.find_first_not_of('\n');U(b==std::string::npos?"":text.substr(b));}
            else{T("<|im_start|>assistant\n");U(text);}
            const json calls=m.contains("tool_calls")?m["tool_calls"]:json();
            if(!calls.is_null() && !calls.is_array())throw std::runtime_error("Invalid tool call history");
            if(calls.is_array())for(size_t c=0;c<calls.size();++c){const auto &call=calls[c];const auto &fn=call.contains("function")?call.at("function"):call;
                if((c==0 && !text.empty()) || c>0)T("\n");
                std::string n=fn.at("name");name(n);T("<tool_call>\n{\"name\": \""+n+"\", \"arguments\": ");
                const auto &args=fn.contains("arguments")?fn.at("arguments"):json::object();
                if(!args.is_object() && !args.is_string())throw std::runtime_error("Invalid tool call arguments");
                U(args.is_string()?args.get<std::string>():pyjson(args));T("}\n</tool_call>");
            }
            T("<|im_end|>\n");continue;
        }
        if(role=="tool"){
            if(i==0 || messages[i-1].at("role")!="tool")T("<|im_start|>user");
            T("\n<tool_response>\n");U(body);T("\n</tool_response>");
            if(i+1==messages.size() || messages[i+1].at("role")!="tool")T("<|im_end|>\n");
            continue;
        }
        throw std::runtime_error("Unsupported tool conversation role");
    }
    T("<|im_start|>assistant\n");return out;
}
// <tool_call>{"name": ..., "arguments": {...}}</tool_call> blocks after optional
// leading text. Anything malformed, undeclared or trailing is refused.
inline json parse_json(const std::string &completion,const json &tools){
    auto definitions=functions(tools);json calls=json::array();
    std::regex call_re(R"(<tool_call>([\s\S]*?)</tool_call>)");size_t consumed=0;
    for(auto it=std::sregex_iterator(completion.begin(),completion.end(),call_re);it!=std::sregex_iterator();++it){
        if(calls.size()>=16)throw std::runtime_error("Too many tool proposals");
        auto match=*it;std::string gap=completion.substr(consumed,match.position()-consumed);
        if(!calls.empty() && gap.find_first_not_of(" \n\t\r")!=std::string::npos)throw std::runtime_error("Text between tool proposals");
        json body;try{body=json::parse(std::string(match[1]));}catch(const json::exception&){throw std::runtime_error("Malformed tool proposal");}
        if(!body.is_object() || !body.contains("name") || !body["name"].is_string())throw std::runtime_error("Malformed tool proposal");
        for(auto k=body.begin();k!=body.end();++k)if(k.key()!="name" && k.key()!="arguments")throw std::runtime_error("Malformed tool proposal");
        std::string n=body["name"];if(!definitions.contains(n))throw std::runtime_error("Model proposed an undeclared tool");
        json args=body.value("arguments",json::object());
        if(args.is_string()){try{args=json::parse(args.get<std::string>());}catch(const json::exception&){throw std::runtime_error("Malformed tool arguments");}}
        validate(definitions[n],args);
        calls.push_back({{"type","function"},{"function",{{"name",n},{"arguments",args}}}});consumed=match.position()+match.length();
    }
    if(completion.find("<tool_call>",consumed)!=std::string::npos || (!calls.empty() && completion.substr(consumed).find_first_not_of(" \n\t\r")!=std::string::npos))throw std::runtime_error("Incomplete tool proposal or trailing content");
    if(calls.empty()){
        // Small Qwen3 models sometimes omit the tags. Only a whole reply that is
        // exactly one {"name","arguments"} object naming a declared tool counts;
        // any other JSON (for example an answer the user asked for) stays text.
        std::string whole=ctrim(completion);
        if(whole.size()>1 && whole.front()=='{' && whole.back()=='}'){
            json body;try{body=json::parse(whole);}catch(const json::exception&){return calls;}
            if(!body.is_object() || !body.contains("name") || !body["name"].is_string() || !definitions.contains(body["name"].get<std::string>()))return calls;
            for(auto k=body.begin();k!=body.end();++k)if(k.key()!="name" && k.key()!="arguments")return calls;
            std::string n=body["name"];json args=body.value("arguments",json::object());
            if(args.is_string()){try{args=json::parse(args.get<std::string>());}catch(const json::exception&){throw std::runtime_error("Malformed tool arguments");}}
            validate(definitions[n],args);
            calls.push_back({{"type","function"},{"function",{{"name",n},{"arguments",args}}}});
        }
    }
    return calls;
}
// The tool format a model architecture is qualified to use, or empty.
inline std::string format_for(const std::string &architecture){
    if(architecture=="qwen3next")return "qwen3_coder_xml";
    if(architecture=="qwen3")return "qwen3_json";
    return "";
}
}
