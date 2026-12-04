// Product-owned bounded inference worker. Protocol/orchestration are ours.
// Tokenization/decode calls adapt llama.cpp examples/simple-chat at the pinned
// revision in vendor/llama.cpp.provenance.json. Upstream MIT notices retained.
#include "llama.h"
#include "json.hpp"
#include "ggml-backend.h"
// Staging llama.cpp API (LLAMA_API-exported) for per-buffer-type model weight bytes.
#include "llama-ext.h"
#include "tools.hpp"
#include <cstdio>
#include <cstring>
#include <mutex>
#include <algorithm>
#include <csignal>
#include <cstdint>
#include <iostream>
#include <map>
#include <random>
#include <string>
#include <vector>
#include <sys/prctl.h>
#include <unistd.h>
using json=nlohmann::json;
static volatile sig_atomic_t cancelled=0;
static void cancel_signal(int) {cancelled=1;}
static void emit(const json &v) {std::cout<<v.dump(-1,' ',false,json::error_handler_t::replace)<<std::endl;}
static std::string hex(const std::string &s) {
    static const char *digits="0123456789abcdef";std::string out;out.reserve(s.size()*2);
    for(unsigned char c:s){out+=digits[c>>4];out+=digits[c&15];}return out;
}
static void batch_tokens(llama_batch_ext *batch,const llama_token *tokens,int count,int position) {
    llama_batch_ext_clear(batch);
    for(int i=0;i<count;++i){int idx=llama_batch_ext_add_token(batch,0,tokens[i]);llama_pos pos=position+i;llama_batch_ext_set_pos(batch,idx,&pos);}
    llama_batch_ext_set_output_logits(batch,count-1,true);
}
static std::mutex log_mutex;
static std::string backend_error;
static std::string failure(const std::string &message){std::lock_guard<std::mutex> guard(log_mutex);return message+(backend_error.empty()?"":": "+backend_error.substr(0,600));}
// Weight placement is measured from the model's allocated backend buffers.
struct placement{size_t gpu=0,host=0;json buffers=json::object();};
static placement measure(const llama_context *ctx,ggml_backend_dev_t gpu){
    placement out;
    for(const auto &[buft,usage]:llama_get_memory_breakdown(ctx)){
        if(!buft || usage.model==0)continue;
        auto dev=ggml_backend_buft_get_device(buft);bool host=ggml_backend_buft_is_host(buft);
        if(gpu && dev==gpu && !host)out.gpu+=usage.model;
        else if(host || !dev || ggml_backend_dev_type(dev)!=GGML_BACKEND_DEVICE_TYPE_GPU)out.host+=usage.model;
        std::string name=ggml_backend_buft_name(buft);out.buffers[name]=out.buffers.value(name,size_t(0))+usage.model;
    }return out;
}
static std::vector<llama_token> tokenize(const llama_vocab *vocab,const fyp_tools::Segments &segments,const std::vector<std::string> &controls,const std::map<std::string,llama_token> &ids){
    std::vector<llama_token> out;if(llama_vocab_get_add_bos(vocab))out.push_back(llama_vocab_bos(vocab));
    for(const auto &piece:fyp_tools::pieces(segments,controls)){
        if(piece.control){out.push_back(ids.at(piece.text));continue;}
        int needed=llama_tokenize(vocab,piece.text.c_str(),piece.text.size(),nullptr,0,false,false);
        if(needed==0)continue;
        if(needed>0 || needed==INT32_MIN)throw std::runtime_error("Tokenization failed");
        size_t at=out.size();out.resize(at+size_t(-needed));
        if(llama_tokenize(vocab,piece.text.c_str(),piece.text.size(),out.data()+at,-needed,false,false)!=-needed)throw std::runtime_error("Tokenization failed");
    }
    if(llama_vocab_get_add_eos(vocab))out.push_back(llama_vocab_eos(vocab));
    return out;
}
static json devices() {
    json result=json::array();
    for(size_t i=0;i<ggml_backend_dev_count();++i){
        auto dev=ggml_backend_dev_get(i);if(ggml_backend_dev_type(dev)!=GGML_BACKEND_DEVICE_TYPE_GPU)continue;
        size_t free=0,total=0;ggml_backend_dev_memory(dev,&free,&total);
        result.push_back({{"id",ggml_backend_dev_name(dev)},{"name",ggml_backend_dev_description(dev)},
            {"free_bytes",free},{"total_bytes",total}});
    }return result;
}
int main(int argc,char **argv) {
    if(argc==2 && std::string(argv[1])=="--version"){emit({{"protocol",1},{"engine","fyp-native"},{"backend_revision","7d7f0287530bc8981690f361d8c1627dbae1c99a"}});return 0;}
    if(argc==2 && std::string(argv[1])=="--hardware"){
        llama_backend_init();emit({{"protocol",1},{"cuda_compiled",bool(FYP_CUDA)},{"gpu_offload",llama_supports_gpu_offload()},{"devices",devices()}});llama_backend_free();return 0;
    }
    if(argc!=4 && argc!=5)return 2;
    json config=argc==5?json::parse(argv[4]):json::object();
    int layers=config.value("gpu_layers",0),context=config.value("context_tokens",4096);
    if(layers< -1 || layers>1000 || context<512 || context>262144)return 2;
    int parent=std::stoi(argv[3]);
    if(prctl(PR_SET_PDEATHSIG,SIGTERM)!=0 || getppid()!=parent)return 3;
    std::signal(SIGUSR1,cancel_signal);
    llama_log_set([](ggml_log_level level,const char *text,void*){
        std::lock_guard<std::mutex> guard(log_mutex);
        if(level>=GGML_LOG_LEVEL_ERROR && backend_error.size()<4096)backend_error+=text;
        std::cerr<<text;
    },nullptr);
    llama_backend_init();
    auto mp=llama_model_default_params();mp.n_gpu_layers=layers;
    std::vector<ggml_backend_dev_t> selected;ggml_backend_dev_t gpu=nullptr;
    auto available=devices();
    if(layers!=0){
        if(!llama_supports_gpu_offload() || available.empty()){emit({{"error","GPU requested but this worker has no compatible accelerator"}});return 6;}
        std::string name=config.value("device",available[0]["id"].get<std::string>());
        auto dev=ggml_backend_dev_by_name(name.c_str());
        if(!dev || ggml_backend_dev_type(dev)!=GGML_BACKEND_DEVICE_TYPE_GPU){emit({{"error","Selected GPU is unavailable"}});return 6;}
        gpu=dev;selected={dev,nullptr};mp.devices=selected.data();mp.split_mode=LLAMA_SPLIT_MODE_NONE;
    }else{selected={nullptr};mp.devices=selected.data();}
    llama_model *model=llama_model_load_from_file(argv[1],mp);
    if(!model){emit({{"error",failure("Model could not be loaded")},{"code","model_load_failed"}});return 4;}
    const llama_vocab *vocab=llama_model_get_vocab(model);
    auto cp=llama_context_default_params();cp.n_ctx=context;cp.n_batch=512;cp.n_ubatch=512;
    cp.offload_kqv=layers!=0;cp.op_offload=layers!=0;cp.flash_attn_type=LLAMA_FLASH_ATTN_TYPE_AUTO;
    cp.n_threads=cp.n_threads_batch=std::clamp(std::stoi(argv[2]),1,16);
    cp.abort_callback=[](void*){return cancelled!=0;};
    llama_context *ctx=llama_init_from_model(model,cp);
    if(!ctx){llama_model_free(model);emit({{"error",failure("The model context could not be allocated")},{"code","context_allocation_failed"}});return 5;}
    auto *batch=llama_batch_ext_init(ctx);auto *sampler=llama_sampler_init_greedy();
    char architecture[128]={};llama_model_meta_val_str(model,"general.architecture",architecture,sizeof(architecture));
    // offloaded/total layers are the loader's assignment (llama-model.cpp), not measured placement.
    int total_layers=llama_model_n_layer(model)+llama_model_n_layer_nextn(model)+1,assigned=layers<0?total_layers:std::min(layers,total_layers);
    auto weights=measure(ctx,gpu);
    if(layers!=0 && weights.gpu==0){llama_batch_ext_free(batch);llama_sampler_free(sampler);llama_free(ctx);llama_model_free(model);emit({{"error","GPU was requested but no model weights were placed on the selected GPU"},{"code","gpu_placement_failed"}});return 7;}
    std::vector<std::string> controls;std::map<std::string,llama_token> control_ids;
    for(llama_token id=0;id<llama_vocab_n_tokens(vocab);++id)if(llama_vocab_get_attr(vocab,id)&LLAMA_TOKEN_ATTR_CONTROL){
        const char *piece=llama_vocab_get_text(vocab,id);if(piece && *piece && control_ids.emplace(piece,id).second)controls.push_back(piece);
    }
    const std::string tool_format=fyp_tools::format_for(architecture);
    emit({{"ready",true},{"protocol",1},{"context_tokens",llama_n_ctx(ctx)},{"architecture",architecture},
        {"tool_format",tool_format.empty()?fyp_tools::json():fyp_tools::json(tool_format)},
        {"compute",weights.gpu>0?"gpu":"cpu"},{"offloaded_layers",assigned},{"total_layers",total_layers},
        {"gpu_weight_bytes",weights.gpu},{"host_weight_bytes",weights.host},{"weight_buffers",weights.buffers},
        {"requested_gpu_layers",layers},{"devices",devices()}});
    std::string line;
    while(std::getline(std::cin,line)) {
        cancelled=0;
        try {
            if(line.size()>262144)throw std::runtime_error("Request exceeds local context limit");
            auto input=fyp_tools::json::parse(line);fyp_tools::Segments prompt;
            bool has_tools=input.contains("tools") && !input["tools"].empty();
            if(has_tools){
                if(tool_format.empty())throw std::runtime_error("Tool formatting is not qualified for this architecture");
                prompt=tool_format=="qwen3_json"?fyp_tools::format_json(input):fyp_tools::format(input);
            }else{
                std::vector<std::string> roles,contents;
                for(auto &message:input.at("messages")){
                    std::string role=message.at("role");
                    if(role!="user" && role!="assistant" && role!="system")throw std::runtime_error("Unsupported message role without tools");
                    roles.push_back(role);contents.push_back(message.at("content"));
                }
                const char *tmpl=llama_model_chat_template(model,nullptr);
                auto render=[&](const std::vector<std::string> &bodies){
                    std::vector<llama_chat_message> messages;
                    for(size_t i=0;i<roles.size();++i)messages.push_back({roles[i].c_str(),bodies[i].c_str()});
                    int n=llama_chat_apply_template(tmpl,messages.data(),messages.size(),true,nullptr,0);
                    if(n<0)throw std::runtime_error("This model's chat template is not supported by this backend yet");
                    std::vector<char> formatted(n+1);
                    n=llama_chat_apply_template(tmpl,messages.data(),messages.size(),true,formatted.data(),formatted.size());
                    if(n<0 || size_t(n)>=formatted.size())throw std::runtime_error("Could not format model input");
                    return std::string(formatted.data(),n);
                };
                // Render once with unique sentinels to learn the trusted scaffolding around each message.
                std::random_device random;std::string nonce;for(int i=0;i<4;++i)nonce+=std::to_string(random());
                std::vector<std::string> sentinels;for(size_t i=0;i<roles.size();++i)sentinels.push_back("[[fyp-sentinel-"+nonce+"-"+std::to_string(i)+"]]");
                prompt=fyp_tools::split_template(render(sentinels),sentinels,contents,render(contents));
            }
            // Preserve the existing CPU test profile's non-thinking Qwen3 mode unless thinking is requested.
            bool think=input.value("think",false) && std::string(architecture)=="qwen3";
            std::string text=fyp_tools::joined(prompt);
            if(std::string(architecture)=="qwen3" && !think && text.find("<think>",text.size()>32?text.size()-32:0)==std::string::npos)
                fyp_tools::add(prompt,"<think>\n\n</think>\n\n",true);
            std::vector<llama_token> tokens=tokenize(vocab,prompt,controls,control_ids);int count=int(tokens.size());
            if(input.value("count_only",false)){emit({{"done",true},{"prompt_tokens",count},{"context_tokens",llama_n_ctx(ctx)}});continue;}
            int maximum=std::clamp(input.value("max_tokens",512),1,2048);
            if(count<=0 || count+maximum>int(llama_n_ctx(ctx)))throw std::runtime_error("Conversation exceeds the configured token context budget");
            llama_memory_clear(llama_get_memory(ctx),true);llama_sampler_reset(sampler);
            int position=0,generated=0;std::string completion;
            static const std::string kThinkOpen="<think>",kThinkClose="</think>";
            enum class ThinkState{kPendingPrefix,kInThink,kAfterThinkNewlines,kVisible};
            ThinkState tstate=ThinkState::kPendingPrefix;
            size_t think_body_start=std::string::npos,think_close_pos=std::string::npos,reasoning_offset=0,visible_offset=0;
            while(position<count && !cancelled) {
                int size=std::min(512,count-position);batch_tokens(batch,tokens.data()+position,size,position);
                if(llama_process(ctx,LLAMA_PROCESS_TYPE_DECODE,batch)!=0){if(cancelled)break;throw std::runtime_error("Prompt evaluation failed");}
                position+=size;
            }
            for(;generated<maximum && !cancelled;++generated) {
                auto token=llama_sampler_sample(sampler,ctx,-1);
                if(llama_vocab_is_eog(vocab,token))break;
                std::vector<char> piece(512);int size=llama_token_to_piece(vocab,token,piece.data(),piece.size(),0,true);
                if(size<0){piece.resize(-size);size=llama_token_to_piece(vocab,token,piece.data(),piece.size(),0,true);}
                if(size<0)throw std::runtime_error("Token decoding failed");
                completion.append(piece.data(),size);
                if(tstate==ThinkState::kPendingPrefix){
                    size_t ws_end=completion.find_first_not_of(" \t\r\n");
                    if(ws_end==std::string::npos){
                        if(completion.size()>32){tstate=ThinkState::kVisible;visible_offset=0;}
                    }else{
                        size_t rem=completion.size()-ws_end;
                        if(rem<kThinkOpen.size()){
                            if(kThinkOpen.compare(0,rem,completion,ws_end,rem)!=0){tstate=ThinkState::kVisible;visible_offset=0;}
                        }else if(completion.compare(ws_end,kThinkOpen.size(),kThinkOpen)==0){
                            tstate=ThinkState::kInThink;
                            think_body_start=ws_end+kThinkOpen.size();
                            reasoning_offset=think_body_start;
                            if(reasoning_offset<completion.size() && completion[reasoning_offset]=='\n')++reasoning_offset;
                        }else{
                            tstate=ThinkState::kVisible;visible_offset=0;
                        }
                    }
                }
                if(tstate==ThinkState::kInThink){
                    size_t close_pos=completion.find(kThinkClose,think_body_start);
                    if(close_pos!=std::string::npos){
                        if(close_pos>reasoning_offset){
                            emit({{"reasoning_hex",hex(completion.substr(reasoning_offset,close_pos-reasoning_offset))}});
                            reasoning_offset=close_pos;
                        }
                        think_close_pos=close_pos;
                        tstate=ThinkState::kAfterThinkNewlines;
                    }else{
                        size_t safe_end=completion.size();
                        size_t avail_len=completion.size()>reasoning_offset?completion.size()-reasoning_offset:0;
                        for(size_t k=std::min(kThinkClose.size()-1,avail_len);k>0;--k){
                            if(kThinkClose.compare(0,k,completion,completion.size()-k,k)==0){safe_end=completion.size()-k;break;}
                        }
                        if(safe_end>reasoning_offset){
                            emit({{"reasoning_hex",hex(completion.substr(reasoning_offset,safe_end-reasoning_offset))}});
                            reasoning_offset=safe_end;
                        }
                    }
                }
                if(tstate==ThinkState::kAfterThinkNewlines){
                    size_t first_vis=completion.find_first_not_of('\n',think_close_pos+kThinkClose.size());
                    if(first_vis!=std::string::npos){tstate=ThinkState::kVisible;visible_offset=first_vis;}
                }
                if(tstate==ThinkState::kVisible && visible_offset<completion.size()){
                    emit({{"piece_hex",hex(completion.substr(visible_offset))}});
                    visible_offset=completion.size();
                }
                batch_tokens(batch,&token,1,position++);
                if(llama_process(ctx,LLAMA_PROCESS_TYPE_DECODE,batch)!=0){if(cancelled)break;throw std::runtime_error("Token evaluation failed");}
            }
            std::string visible_completion,reasoning_text;
            if(tstate==ThinkState::kPendingPrefix){
                size_t ws_end=completion.find_first_not_of(" \t\r\n");
                bool partial_open=(ws_end!=std::string::npos && completion.size()-ws_end<kThinkOpen.size()
                                   && kThinkOpen.compare(0,completion.size()-ws_end,completion,ws_end,completion.size()-ws_end)==0);
                if(!(cancelled && think && (ws_end==std::string::npos || partial_open))){
                    if(visible_offset<completion.size()){
                        emit({{"piece_hex",hex(completion.substr(visible_offset))}});
                        visible_offset=completion.size();
                    }
                    visible_completion=completion;
                }
            }else if(tstate==ThinkState::kInThink){
                if(completion.size()>reasoning_offset){
                    emit({{"reasoning_hex",hex(completion.substr(reasoning_offset))}});
                    reasoning_offset=completion.size();
                }
                reasoning_text=fyp_tools::strip_newlines(completion.substr(think_body_start));
                visible_completion.clear();
            }else if(think_body_start!=std::string::npos){
                fyp_tools::split_reasoning(completion,visible_completion,reasoning_text);
            }else{
                visible_completion=completion;
            }
            json terminal={{"done",true},{"cancelled",cancelled!=0},{"eval_count",generated},{"prompt_tokens",count}};
            if(think)terminal["thinking_enabled"]=true;
            if(think || !reasoning_text.empty())terminal["reasoning"]=reasoning_text;
            // An unreadable proposal is reported as data for the supervisor to
            // record; the visible text was already streamed and nothing runs here.
            if(has_tools && !cancelled){
                try{terminal["tool_calls"]=tool_format=="qwen3_json"?fyp_tools::parse_json(visible_completion,input["tools"]):fyp_tools::parse(visible_completion,input["tools"]);}
                catch(const std::exception &e){terminal["tool_calls"]=fyp_tools::json::array();terminal["tool_call_error"]=e.what();}
            }
            emit(terminal);
        } catch(const std::exception &e){emit({{"error",e.what()},{"done",true}});}
    }
    llama_batch_ext_free(batch);llama_sampler_free(sampler);llama_free(ctx);llama_model_free(model);llama_backend_free();return 0;
}
