import streamlit as st
import requests
import pandas as pd
from datetime import datetime
import os
import time
from dotenv import load_dotenv

# 尝试导入图谱可视化库
try:
    from pyvis.network import Network
    import streamlit.components.v1 as components
    HAS_PYVIS = True
except ImportError:
    HAS_PYVIS = False

# 加载环境变量
load_dotenv()

st.set_page_config(page_title="ChainGuard - 高级链上风控终端", layout="wide")
st.title("🔒 ChainGuard - 资金流向图谱与多跳深挖系统")

# ====================== 1. 核心资产白名单与术语库 ======================
CORE_CONTRACTS = {
    1: {"0xdac17f958d2ee523a2206206994597c13d831ec7": "USDT", "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48": "USDC", "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2": "WETH"},
    56: {"0x55d398326f99059ff775485246999027b3197955": "USDT", "0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d": "USDC", "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c": "WBNB"},
    "TRON": {"TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t": "USDT", "TE787WW9S76Yn59fF775485246999027B": "USDC"}
}

KNOWN_LABELS = {
    "0x28c6c06298d514db089934071355e5743bf21d60": "Binance 14 (交易所)",
    "0x3f5ce5fbfe3e9af3971dd833d26ba9b5c936f0be": "Binance 8 (交易所)",
    "0x8894e0a0c962cb723c1976a4421c95949be2d4e3": "Binance Hot Wallet (BSC)",
    "0xdef1c0ded9bec7f1a1670819833240f027b25eff": "1inch Router (协议)",
    "0x7a250d5630b4cf539739df2c5dacb4c659f2488d": "Uniswap V2 Router (协议)",
    "0x10ed43c718714eb63d5aa57b78b54704e256024e": "PancakeSwap Router (协议)",
    "T9yD14Nj9j7xAB4dbF775485246999027B": "Poloniex 钱包 (波场交易所)"
}

# 交易方式释义字典（用于总结解释）
METHOD_EXPLANATION = {
    "转账": "基础的主币发送，常用于钱包间的直接打款或资金归集。",
    "代币转账": "稳定币或山寨币的直接转移，常见于场外交易(OTC)或资产隐匿。",
    "approve": "授权智能合约操作自身资产。如果授权给未知合约，极有可能是遭受了钓鱼攻击(Phishing)。",
    "swap": "在去中心化交易所(DEX)内进行资产兑换。洗钱团伙常以此手法将高风险资产(如黑U)洗成干净的主流币。",
    "transfer": "同基础转账，针对ERC20/TRC20的标准动作。",
    "transferfrom": "合约直接从账户中代扣资产，通常发生在中了木马授权(Approve)之后的盗币环节。",
    "deposit": "向某协议或跨链桥存入资产，是跨链洗钱、混币器隐匿资金的典型前置动作。",
    "withdraw": "从协议或交易所提现，往往是资金套现离场的标志。"
}

# ====================== 2. Sidebar 配置 ======================
with st.sidebar:
    st.header("🔑 API 配置")
    # 默认值已改为提供的 ETH API Key
    etherscan_key = st.text_input("Etherscan API Key", value=os.getenv("ETHERSCAN_API_KEY", "IG1QDVBRWRP9BM7GD36WATU9M1YX7RGTJG"), type="password", help="仅ETH需要，BSC与TRON已切至免费公共节点").strip()
    
    st.header("📡 链选择")
    chain = st.selectbox("选择要分析的公链", ["Ethereum (ETH)", "BSC (BNB Chain)", "TRON (TRC20)"])
    
    is_tron = "TRON" in chain
    current_chain_id = 1 if "ETH" in chain else (56 if "BSC" in chain else "TRON")
    native_symbol = "ETH" if "ETH" in chain else ("BNB" if "BSC" in chain else "TRX")

# ====================== 3. EVM 双核驱动引擎 ======================
def evm_api_call(params, chain_id):
    if chain_id == 1:
        url = "https://api.etherscan.io/v2/api"
        params["chainid"] = 1
        params["apikey"] = etherscan_key
    elif chain_id == 56:
        url = "https://bsc.blockscout.com/api" 
        if "apikey" in params: del params["apikey"]
        if "chainid" in params: del params["chainid"]
    else: return {"error": "未受支持的 EVM 链ID"}

    try: 
        resp = requests.get(url, params=params, verify=False, timeout=15)
        resp.raise_for_status() # 检查 HTTP 错误状态码
        return resp.json()
    except requests.exceptions.RequestException as e:
        return {"error": "网络请求异常", "details": str(e)}
    except ValueError as e:
        return {"error": "返回非JSON数据", "details": str(e)}
    except Exception as e:
        return {"error": "未知错误", "details": str(e)}

def get_evm_native_balance(address, chain_id):
    resp = evm_api_call({"module": "account", "action": "balance", "address": address, "tag": "latest"}, chain_id)
    if "error" in resp:
        st.warning(f"获取余额时遇到网络问题: {resp.get('details')}")
        return 0.0
    return float(resp.get('result', 0)) / (10**18) if resp.get('status') == '1' else 0.0

def get_evm_token_balance(address, chain_id, contract_address, decimals):
    resp = evm_api_call({"module": "account", "action": "tokenbalance", "contractaddress": contract_address, "address": address, "tag": "latest"}, chain_id)
    if "error" in resp: return 0.0
    return float(resp.get('result', 0)) / (10**decimals) if resp.get('status') == '1' else 0.0

def parse_evm_txs(tx_list, address, is_token=False, token_symbol=""):
    records = []
    if not tx_list or not isinstance(tx_list, list): return records
    try:
        for tx in tx_list:
            if tx.get('isError') == '1': continue
            direction_flag = "IN" if tx.get('to', '').strip().lower() == address.strip().lower() else "OUT"
            decimals = int(tx.get('tokenDecimal', 18)) if is_token else 18
            value = float(tx.get('value', 0)) / (10**decimals)
            if value == 0: continue
                
            func_name = tx.get('functionName', '')
            method = func_name.split('(')[0] if func_name else ('转账' if tx.get('methodId', '') in ['0x', ''] else f"合约调用 ({tx.get('methodId')[:8]})")
            if is_token and method == '转账': method = '代币转账'
                
            counterparty = tx.get('from', '') if direction_flag == "IN" else tx.get('to', '')
            dir_str = f"流入 (来自 ...{counterparty[-4:]})" if direction_flag == "IN" else f"流出 (至 ...{counterparty[-4:]})"
            sym = tx.get('tokenSymbol', token_symbol)
            
            records.append({
                "时间": datetime.fromtimestamp(int(tx['timeStamp'])).strftime('%Y-%m-%d %H:%M:%S'),
                "交易方式": method, "方向": dir_str, "数量": round(value, 4), "币种": sym,
                "时间戳": int(tx['timeStamp']), "完整交互地址": counterparty
            })
    except KeyError as e:
        st.warning(f"数据解析异常，返回结果中缺少必需字段: {str(e)}")
    return records

# ====================== 4. TRON 波场网络核心引擎 ======================
def fetch_tron_grid_data(address, limit=50):
    headers = {'Content-Type': 'application/json', 'User-Agent': 'Mozilla/5.0'}
    trx_bal, usdt_bal, usdc_bal = 0.0, 0.0, 0.0
    records = []
    
    try:
        node_url = f"https://api.trongrid.io/v1/accounts/{address}"
        response = requests.get(node_url, headers=headers, timeout=10)
        response.raise_for_status()
        resp_json = response.json()
        if resp_json.get('success') and resp_json.get('data'):
            acc_info = resp_json['data'][0]
            trx_bal = float(acc_info.get('balance', 0)) / (10**6)
            for token_info in acc_info.get('trc20', []):
                for c_addr, val in token_info.items():
                    if c_addr == "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t": usdt_bal = float(val) / (10**6)
                    elif c_addr == "TE787WW9S76Yn59fF775485246999027B": usdc_bal = float(val) / (10**6)
    except requests.exceptions.RequestException as e:
        st.warning(f"获取波场余额信息时网络异常: {str(e)}")
    except KeyError as e:
        st.warning(f"波场余额解析异常: {str(e)}")

    try:
        tx_url = f"https://api.trongrid.io/v1/accounts/{address}/transactions/trc20?limit={limit}"
        tx_response = requests.get(tx_url, headers=headers, timeout=10)
        tx_response.raise_for_status()
        tx_json = tx_response.json()
        
        if tx_json.get('success') and tx_json.get('data'):
            for tx in tx_json['data']:
                sym = tx.get('token_info', {}).get('symbol', '').upper()
                c_addr = tx.get('token_info', {}).get('address', '')
                if sym == 'USDT' and c_addr != "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t": continue
                if sym not in ['USDT', 'USDC']: continue
                
                decimals = int(tx.get('token_info', {}).get('decimals', 6))
                value = float(tx.get('value', 0)) / (10**decimals)
                if value == 0: continue
                
                direction_flag = "IN" if tx.get('to', '').strip().lower() == address.strip().lower() else "OUT"
                counterparty = tx.get('from') if direction_flag == "IN" else tx.get('to')
                dir_str = f"流入 (来自 ...{counterparty[-4:]})" if direction_flag == "IN" else f"流出 (至 ...{counterparty[-4:]})"
                
                records.append({
                    "时间": datetime.fromtimestamp(int(tx['block_timestamp'])/1000).strftime('%Y-%m-%d %H:%M:%S'),
                    "交易方式": "代币转账", "方向": dir_str, "数量": round(value, 4), "币种": sym,
                    "时间戳": int(tx['block_timestamp']/1000), "完整交互地址": counterparty
                })
    except (requests.exceptions.RequestException, KeyError) as e:
        st.warning(f"波场历史明细抓取异常: {str(e)}")
        
    return trx_bal, usdt_bal, usdc_bal, records

# ====================== 5. 递归多跳穿透引擎 (Recursive Engine) ======================
def trace_funds_recursively(address, chain_id, is_tron, current_depth, max_depth, safe_whitelist):
    """递归追踪资金流向，捕获最大金额并向下渗透"""
    if current_depth > max_depth:
        return pd.DataFrame()
        
    hop_df = pd.DataFrame()
    records = []
    
    # 抓取当前节点数据
    if is_tron:
        _, _, _, hop_data = fetch_tron_grid_data(address, limit=20)
        hop_df = pd.DataFrame(hop_data)
    else:
        h_params = {"address": address, "startblock": 0, "endblock": 99999999, "page": 1, "offset": 20, "sort": "desc"}
        h_resp = evm_api_call({"module": "account", "action": "tokentx", **h_params}, chain_id)
        if "error" not in h_resp:
            h_txs = h_resp.get('result', [])
            if isinstance(h_txs, list):
                h_purged = [tx for tx in h_txs if tx.get('contractAddress', '').lower() in safe_whitelist]
                for tx in h_purged: tx['tokenSymbol'] = safe_whitelist[tx['contractAddress'].lower()]
                hop_df = pd.DataFrame(parse_evm_txs(h_purged, address, is_token=True))
    
    if not hop_df.empty:
        hop_df['被追踪的跳板'] = address
        hop_df['穿透层数'] = current_depth
        records.append(hop_df)
        
        # 寻找本层单笔最大去向/来源，继续下一层递归
        largest_tx = hop_df.iloc[hop_df['数量'].argmax()]
        largest_counterparty = largest_tx['完整交互地址']
        
        # 如果对手方不是交易所（交易所是死胡同，洗钱查到这也断了），则继续深挖
        if "交易所" not in KNOWN_LABELS.get(largest_counterparty.lower(), ""):
            next_hop_df = trace_funds_recursively(largest_counterparty, chain_id, is_tron, current_depth + 1, max_depth, safe_whitelist)
            if not next_hop_df.empty:
                records.append(next_hop_df)
                
    return pd.concat(records, ignore_index=True) if records else pd.DataFrame()

# ====================== 6. 核心图谱绘制模块 (Graph) ======================
def generate_graph(df, target_addr, multi_hop_df=None):
    """Tab 1 专用：单节点深度画像图谱 (支持多级跳板)"""
    if not HAS_PYVIS: return None
    net = Network(height="450px", width="100%", bgcolor="#f8f9fa", font_color="#1a1a1a", directed=True)
    target_label = KNOWN_LABELS.get(target_addr.lower(), f"🎯 目标 ({target_addr[-6:]})")
    net.add_node(target_addr, label=target_label, color="#e63946", size=25, title=target_addr)
    
    top_txs = df.nlargest(20, '数量')
    for _, row in top_txs.iterrows():
        c_addr = row['完整交互地址']
        c_label = KNOWN_LABELS.get(c_addr.lower(), f"...{c_addr[-4:]}")
        is_exchange = "交易所" in c_label
        node_color = "#f4a261" if is_exchange else "#457b9d"
        net.add_node(c_addr, label=c_label, color=node_color, size=15 if is_exchange else 12, title=c_addr)
        
        edge_title = f"{row['数量']} {row['币种']}"
        if "流入" in row['方向']: net.add_edge(c_addr, target_addr, title=edge_title, color="#2a9d8f")
        else: net.add_edge(target_addr, c_addr, title=edge_title, color="#e76f51")
            
    # 渲染 N-Hop 递归追踪层
    if multi_hop_df is not None and not multi_hop_df.empty:
        for depth in sorted(multi_hop_df['穿透层数'].unique()):
            depth_df = multi_hop_df[multi_hop_df['穿透层数'] == depth]
            for hop_addr, group in depth_df.groupby('被追踪的跳板'):
                top_hops = group.nlargest(3, '数量') # 每层只取最大3笔防过度拥挤
                for _, row in top_hops.iterrows():
                    h_next = row['完整交互地址']
                    h_label = KNOWN_LABELS.get(h_next.lower(), f"🕵️ L{depth} 级隐匿 ({h_next[-4:]})")
                    net.add_node(h_next, label=h_label, color="#2b2d42", size=10, title=h_next)
                    
                    if "流入" in row['方向']: 
                        net.add_edge(h_next, hop_addr, title=f"L{depth} 级归集: {row['数量']}", color="#8d99ae", dashes=True)
                    else: 
                        net.add_edge(hop_addr, h_next, title=f"L{depth} 级转移: {row['数量']}", color="#8d99ae", dashes=True)

    net.save_graph("fund_graph.html")
    with open("fund_graph.html", 'r', encoding='utf-8') as f: return f.read()

def generate_cluster_graph(shared_hubs):
    """Tab 2 专用：团伙交集探测图谱"""
    if not HAS_PYVIS: return None
    net = Network(height="520px", width="100%", bgcolor="#f8f9fa", font_color="#1a1a1a", directed=True)
    added_nodes = set()
    
    for hub, interactions in shared_hubs.items():
        if hub not in added_nodes:
            hub_label = KNOWN_LABELS.get(hub.lower(), f"⚠️ 核心跳板\n({hub[-6:]})")
            net.add_node(hub, label=hub_label, color="#e63946", size=30, title=hub, shape="star")
            added_nodes.add(hub)
        
        for input_addr, txs in interactions.items():
            if input_addr not in added_nodes:
                net.add_node(input_addr, label=f"🎯 嫌疑人 ({input_addr[-4:]})", color="#1d3557", size=15, title=input_addr)
                added_nodes.add(input_addr)
            
            in_count = sum(1 for t in txs if "流入" in t["方向"])
            out_count = sum(1 for t in txs if "流出" in t["方向"])
            
            if out_count > 0: net.add_edge(input_addr, hub, title=f"嫌疑人转出 {out_count} 笔", color="#f4a261")
            if in_count > 0:  net.add_edge(hub, input_addr, title=f"跳板转入 {in_count} 笔", color="#2a9d8f")

    net.save_graph("cluster_graph.html")
    with open("cluster_graph.html", 'r', encoding='utf-8') as f: return f.read()

# ====================== 7. 前端主控逻辑 ======================
tab1, tab2, tab3 = st.tabs(["📊 画像与资金分析", "🕸️ 充提群组交集探测", "🚨 预警设置"])

# -------------------------- TAB 1: 画像与资金分析 --------------------------
with tab1:
    col1, col2 = st.columns(2)
    with col1:
        address = st.text_input("🔍 目标钱包地址 (自动适配 0x 或 T 开头)", placeholder="输入要分析的单点嫌疑地址").strip()
    with col2:
        # 新增的递归配置 UI
        penetration_depth = st.number_input("🔗 自动穿透层数 (N-Hop)", min_value=0, max_value=4, value=1, help="自动向下深挖最大单笔资金的去向，0表示不穿透，最多4层")
    
    can_run = False
    if is_tron and address: can_run = True
    elif current_chain_id == 1 and address and etherscan_key: can_run = True
    elif current_chain_id == 56 and address: can_run = True  
    
    if st.button("🚀 开始深度分析", type="primary"):
        if not can_run:
            st.error("🚨 启动失败：查询 Ethereum 链必须具备有效的 Etherscan API Key！")
            st.stop()
            
        with st.spinner("数据请求与分析运算中..."):
            clean_records = []
            hop_records_df = pd.DataFrame()
            safe_whitelist = CORE_CONTRACTS.get(current_chain_id, {})
            
            if is_tron:
                if not address.startswith('T'):
                    st.error("🚨 格式错误：TRON 链钱包地址必须以大写字母 'T' 开头！")
                    st.stop()
                trx_bal, usdt_bal, usdc_bal, clean_records = fetch_tron_grid_data(address)
                st.divider()
                st.markdown(f"### 🤖 地址画像判定: **波场网络个人钱包**")
                st.subheader("💰 波场网络核心资产实时余额")
                b_col1, b_col2, b_col3 = st.columns(3)
                b_col1.metric("TRX 余额", f"{trx_bal:,.4f}")
                b_col2.metric("TRC20-USDT 余额", f"{usdt_bal:,.2f}")
                b_col3.metric("TRC20-USDC 余额", f"{usdc_bal:,.2f}")
                
            else:
                if not address.startswith('0x'):
                    st.error("🚨 格式错误：EVM（ETH/BSC）钱包地址必须以 '0x' 开头！")
                    st.stop()
                
                eth_balance = get_evm_native_balance(address, 1) if current_chain_id == 1 else 0
                bnb_balance = get_evm_native_balance(address, 56) if current_chain_id == 56 else 0
                usdt_contract = "0xdac17f958d2ee523a2206206994597c13d831ec7" if current_chain_id == 1 else "0x55d398326f99059ff775485246999027b3197955"
                usdc_contract = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48" if current_chain_id == 1 else "0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d"
                usdt_balance = get_evm_token_balance(address, current_chain_id, usdt_contract, 6 if current_chain_id==1 else 18)
                usdc_balance = get_evm_token_balance(address, current_chain_id, usdc_contract, 6 if current_chain_id==1 else 18)
                
                st.divider()
                identity = KNOWN_LABELS.get(address.lower(), "个人钱包 / 未知合约")
                st.markdown(f"### 🤖 地址画像判定: **{identity}**")
                st.subheader("💰 EVM网络核心资产实时余额")
                b_col1, b_col2, b_col3, b_col4 = st.columns(4)
                b_col1.metric("ETH 余额", f"{eth_balance:,.4f}")
                b_col2.metric("BNB 余额", f"{bnb_balance:,.4f}")
                b_col3.metric(f"USDT 余额 ({chain[:3]})", f"{usdt_balance:,.2f}")
                b_col4.metric(f"USDC 余额 ({chain[:3]})", f"{usdc_balance:,.2f}")
                
                common_params = {"address": address, "startblock": 0, "endblock": 99999999, "page": 1, "offset": 500, "sort": "desc"}
                
                n_resp = evm_api_call({"module": "account", "action": "txlist", **common_params}, current_chain_id)
                i_resp = evm_api_call({"module": "account", "action": "txlistinternal", **common_params}, current_chain_id)
                t_resp = evm_api_call({"module": "account", "action": "tokentx", **common_params}, current_chain_id)
                
                if "error" in n_resp: st.warning(f"获取常规交易失败: {n_resp.get('details')}")
                else: clean_records += parse_evm_txs(n_resp.get('result', []), address, is_token=False, token_symbol=native_symbol)
                
                if "error" not in i_resp: clean_records += parse_evm_txs(i_resp.get('result', []), address, is_token=False, token_symbol=native_symbol)
                
                if "error" in t_resp: st.warning(f"获取代币交易失败: {t_resp.get('details')}")
                else:
                    t_txs = t_resp.get('result', [])
                    if isinstance(t_txs, list):
                        purged = [tx for tx in t_txs if tx.get('contractAddress', '').lower() in safe_whitelist]
                        for tx in purged: tx['tokenSymbol'] = safe_whitelist[tx['contractAddress'].lower()]
                        clean_records += parse_evm_txs(purged, address, is_token=True)

            full_df = pd.DataFrame(clean_records)
            if not full_df.empty:
                full_df = full_df.reset_index(drop=True)
                earliest_tx = full_df.iloc[full_df['时间戳'].argmin()]
                largest_tx = full_df.iloc[full_df['数量'].argmax()]
                freq_addr = full_df['完整交互地址'].value_counts().idxmax()
                freq_count = full_df['完整交互地址'].value_counts().max()
                largest_counterparty = largest_tx['完整交互地址']
                
                # 启用递归穿透追踪
                if penetration_depth > 0 and "交易所" not in KNOWN_LABELS.get(largest_counterparty.lower(), ""):
                    hop_records_df = trace_funds_recursively(largest_counterparty, current_chain_id, is_tron, 1, penetration_depth, safe_whitelist)
                
                st.divider()
                st.subheader("🕵️‍♂️ 关键关联方特征 (过滤钓鱼后的核心数据)")
                r_col1, r_col2, r_col3 = st.columns(3)
                e_addr, e_dir = earliest_tx['完整交互地址'], "流入" if "流入" in earliest_tx['方向'] else "流出"
                r_col1.info(f"**初次交互方**\n\n`{KNOWN_LABELS.get(e_addr.lower(), e_addr)}`\n\n*时间: {earliest_tx['时间']}*\n*动作: {e_dir}*")
                f_txs = full_df[full_df['完整交互地址'].str.lower() == freq_addr.lower()]
                f_in, f_out = len(f_txs[f_txs['方向'].str.contains('流入')]), len(f_txs[f_txs['方向'].str.contains('流出')])
                f_dir = "全部为流入" if f_in > 0 and f_out == 0 else ("全部为流出" if f_out > 0 and f_in == 0 else f"双向交互 (流入{f_in}次, 流出{f_out}次)")
                r_col2.success(f"**最密集接触方**\n\n`{KNOWN_LABELS.get(freq_addr.lower(), freq_addr)}`\n\n*总共交易: {freq_count} 次*\n*动作特征: {f_dir}*")
                l_addr, l_dir = largest_tx['完整交互地址'], "流入" if "流入" in largest_tx['方向'] else "流出"
                r_col3.warning(f"**单笔最大金额方**\n\n`{KNOWN_LABELS.get(l_addr.lower(), l_addr)}`\n\n*数额: {largest_tx['数量']:,.2f} {largest_tx['币种']}*\n*单次动作: {l_dir}*")

                st.divider()
                st.subheader("🕸️ 资金关系可视化图谱 (Graph)")
                if HAS_PYVIS:
                    graph_html = generate_graph(full_df, address, hop_records_df)
                    components.html(graph_html, height=460)
                else: st.warning("⚠️ 需在命令行运行 `pip install pyvis` 安装依赖以渲染图谱。")

                st.divider()
                st.subheader("💡 资金流向宏观结论")
                
                # ====== 新增：行为方式研判 ======
                unique_methods = full_df['交易方式'].unique()
                st.markdown("#### 🔍 历史行为特征扫描")
                for method in unique_methods:
                    # 将转账方法标准化为小写，并去掉后面的参数部分
                    clean_method = method.split()[0].lower() if method else "未知"
                    # 从解释字典中匹配，未命中的给默认解释
                    explanation = next((v for k, v in METHOD_EXPLANATION.items() if k.lower() in clean_method), "非常规合约调用，可能为参与 DeFi 协议或其他智能合约交互。")
                    st.markdown(f"- **{method}**: {explanation}")
                st.markdown("---")
                
                conclusions = []
                native_in = full_df[(full_df['币种'] == native_symbol) & (full_df['方向'].str.contains('流入'))]['数量'].sum()
                native_out = full_df[(full_df['币种'] == native_symbol) & (full_df['方向'].str.contains('流出'))]['数量'].sum()
                if native_in > 0 or native_out > 0:
                    conclusions.append(f"- **{native_symbol} (原生币)**：近期流入 {native_in:.4f}个，流出 {native_out:.4f}个。呈现 **{'净流入 (囤积/收款为主)' if (native_in - native_out) > 0 else '净流出 (消耗/转账为主)'}**。")
                stable_in = full_df[(full_df['币种'].str.upper().str.contains('USD')) & (full_df['方向'].str.contains('流入'))]['数量'].sum()
                stable_out = full_df[(full_df['币种'].str.upper().str.contains('USD')) & (full_df['方向'].str.contains('流出'))]['数量'].sum()
                if stable_in > 0 or stable_out > 0:
                    conclusions.append(f"- **稳定币 (USDT/USDC)**：近期流入 {stable_in:,.2f}个，流出 {stable_out:,.2f}个。净流动 **{(stable_in - stable_out):,.2f}个** ({'入金/套现' if (stable_in - stable_out) > 0 else '出金/投资'})。")
                for c in conclusions: st.markdown(c)
                
                st.markdown("#### 🔄 核心资产主要流向趋势图")
                for sym in [native_symbol, 'USDT', 'USDC']:
                    sym_df = full_df[full_df['币种'].str.upper() == sym.upper()]
                    if not sym_df.empty:
                        in_df, out_df = sym_df[sym_df['方向'].str.contains('流入')], sym_df[sym_df['方向'].str.contains('流出')]
                        top_in = in_df.groupby('完整交互地址')['数量'].sum().idxmax() if not in_df.empty else None
                        top_out = out_df.groupby('完整交互地址')['数量'].sum().idxmax() if not out_df.empty else None
                        in_label = f"{KNOWN_LABELS.get(top_in.lower(), top_in)} 流入 {in_df.groupby('完整交互地址')['数量'].sum().max():,.2f}个" if top_in else "无外部流入"
                        out_label = f"流出至 {KNOWN_LABELS.get(top_out.lower(), top_out)} {out_df.groupby('完整交互地址')['数量'].sum().max():,.2f}个" if top_out else "未向外流出"
                        st.write(f"**【{sym} 基础轨迹】**：{in_label} ➡️ 🎯 本地址 ➡️ {out_label}")

                if not hop_records_df.empty:
                    st.info(f"🚨 **【多层穿透追踪报告 ({penetration_depth}-Hop)】**\n\n系统已沿着最大资金轨迹自动向下渗透了 **{hop_records_df['穿透层数'].max()}** 层。具体各层的关键分散/归集动作请参考上方的 **网络可视化图谱 (虚线部分)**。")

                st.subheader("💵 核心资产交易明细")
                st.dataframe(full_df.drop(columns=['时间戳', '完整交互地址']).sort_values(by="时间", ascending=False).head(50), use_container_width=True, hide_index=True)
            else:
                st.info("该地址在近期未发现安全转账轨迹。")

# -------------------------- TAB 2: 充提群组交集探测 (Sybil/Cluster Analysis) --------------------------
with tab2:
    st.markdown("### 🕸️ 充提群组交集探测 (实体同源判定)")
    st.write("将多个看似毫无关联的交易所充提地址放入下方。系统将自动抓取他们的历史明细，**挖掘并曝光出他们共同接触过的【隐藏中间人 (跳板)】**。用于判定同伙归集、关联洗钱或女巫攻击。")
    
    batch_addresses_input = st.text_area("📝 输入可疑用户群组地址 (每行一个，建议 3~10 个以内)", height=150, placeholder="地址 A\n地址 C\n地址 D...")
    
    if st.button("📡 启动高危交集碰撞探测", type="primary"):
        batch_addrs = [addr.strip() for addr in batch_addresses_input.split('\n') if addr.strip()]
        
        if len(batch_addrs) < 2:
            st.warning("交集探测至少需要输入 2 个以上的地址！")
        elif len(batch_addrs) > 10:
            st.warning("为防止触发公共节点防火墙拦截，单次碰撞最多允许 10 个地址！")
        elif current_chain_id == 1 and not etherscan_key:
            st.error("扫描 Ethereum 链需要配置 API Key。")
        else:
            with st.spinner(f"正在交叉扫描 {len(batch_addrs)} 个嫌疑地址的历史对手方，可能需要数十秒，请耐心等待..."):
                results = []
                counterparty_map = {} 
                safe_whitelist = CORE_CONTRACTS.get(current_chain_id, {})
                progress_bar = st.progress(0)
                
                for idx, b_addr in enumerate(batch_addrs):
                    progress_bar.progress((idx + 1) / len(batch_addrs))
                    label = KNOWN_LABELS.get(b_addr.lower(), f"...{b_addr[-6:]}")
                    
                    if is_tron:
                        if not b_addr.startswith('T'):
                            results.append({"涉案地址": label, "原生币 (TRX)": 0, "USDT": 0, "USDC": 0, "状态": "❌ 格式错误"})
                            continue
                        
                        t_trx, t_usdt, t_usdc, t_records = fetch_tron_grid_data(b_addr, limit=50)
                        results.append({"涉案地址": label, "原生币 (TRX)": t_trx, "USDT": t_usdt, "USDC": t_usdc, "状态": "✅ 抓取成功"})
                        
                        for r in t_records:
                            cp = r['完整交互地址']
                            if cp not in counterparty_map: counterparty_map[cp] = {}
                            if b_addr not in counterparty_map[cp]: counterparty_map[cp][b_addr] = []
                            counterparty_map[cp][b_addr].append({"时间": r["时间"], "方向": r["方向"], "金额": f"{r['数量']} {r['币种']}"})
                        time.sleep(1.2)
                        
                    else:
                        if not b_addr.startswith('0x'):
                            results.append({"涉案地址": label, f"原生币 ({native_symbol})": 0, "USDT": 0, "USDC": 0, "状态": "❌ 格式错误"})
                            continue
                        
                        eth_b = get_evm_native_balance(b_addr, current_chain_id)
                        usdt_c = "0xdac17f958d2ee523a2206206994597c13d831ec7" if current_chain_id == 1 else "0x55d398326f99059ff775485246999027b3197955"
                        usdc_c = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48" if current_chain_id == 1 else "0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d"
                        usdt_b = get_evm_token_balance(b_addr, current_chain_id, usdt_c, 6 if current_chain_id==1 else 18)
                        usdc_b = get_evm_token_balance(b_addr, current_chain_id, usdc_c, 6 if current_chain_id==1 else 18)
                        
                        results.append({"涉案地址": label, f"原生币 ({native_symbol})": eth_b, "USDT": usdt_b, "USDC": usdc_b, "状态": "✅ 抓取成功"})
                        
                        common_params = {"address": b_addr, "startblock": 0, "endblock": 99999999, "page": 1, "offset": 100, "sort": "desc"}
                        delay = 1.5 if current_chain_id == 56 else 0.3
                        try:
                            time.sleep(delay)
                            n_resp = evm_api_call({"module": "account", "action": "txlist", **common_params}, current_chain_id)
                            time.sleep(delay)
                            t_resp = evm_api_call({"module": "account", "action": "tokentx", **common_params}, current_chain_id)
                            
                            evm_records = []
                            if "error" not in n_resp: evm_records += parse_evm_txs(n_resp.get('result', []), b_addr, False, native_symbol)
                            if "error" not in t_resp:
                                t_txs = t_resp.get('result', [])
                                if isinstance(t_txs, list):
                                    purged = [tx for tx in t_txs if tx.get('contractAddress', '').lower() in safe_whitelist]
                                    evm_records += parse_evm_txs(purged, b_addr, True)
                                
                            for r in evm_records:
                                cp = r['完整交互地址']
                                if cp not in counterparty_map: counterparty_map[cp] = {}
                                if b_addr not in counterparty_map[cp]: counterparty_map[cp][b_addr] = []
                                counterparty_map[cp][b_addr].append({"时间": r["时间"], "方向": r["方向"], "金额": f"{r['数量']} {r['币种']}"})
                        except Exception as e: 
                            st.warning(f"交叉处理 {b_addr} 时出错: {str(e)}")

                # --- 渲染分析报告 ---
                st.divider()
                st.subheader("🕵️‍♂️ 隐藏资金跳板侦测结果")
                
                shared_hubs = {cp: interactions for cp, interactions in counterparty_map.items() if len(interactions) >= 2}
                shared_hubs = {cp: interactions for cp, interactions in shared_hubs.items() if "交易所" not in KNOWN_LABELS.get(cp.lower(), "")}
                
                if shared_hubs:
                    st.error("🚨 **高危警告：发现群组地址之间存在共同的资金链路交集！这些充提用户极有可能属于同一团伙或使用同一场外 OTC 通道。**")
                    
                    max_hub = max(shared_hubs.keys(), key=lambda k: len(shared_hubs[k]))
                    st.markdown(f"""
                    ### 📋 团伙研判风控总结
                    本次共扫描 **{len(batch_addrs)}** 个涉案地址，成功挖掘出 **{len(shared_hubs)}** 个隐藏的非官方资金交集点。
                    其中，最核心的隐蔽跳板为 `{max_hub}`，它同时与 **{len(shared_hubs[max_hub])}** 个嫌疑地址发生了资金往来。这呈现出了极高风险的**「资金归集/同源分发特征」**，建议将该跳板地址列为首要布控目标。
                    """)
                    
                    st.markdown("### 🕸️ 团伙交集网络拓扑图 (Cluster Graph)")
                    if HAS_PYVIS:
                        cluster_graph_html = generate_cluster_graph(shared_hubs)
                        components.html(cluster_graph_html, height=540)
                    else:
                        st.warning("⚠️ 需在命令行运行 `pip install pyvis` 安装依赖以渲染图谱。")

                    st.markdown("### 📝 交集跳板交易明细卡片")
                    for cp, interactions in shared_hubs.items():
                        identity = KNOWN_LABELS.get(cp.lower(), "⚠️ 隐秘中转钱包 (疑似地下OTC或洗钱归集点)")
                        with st.expander(f"🎯 揪出共用跳板: {cp} ｜ 共关联 {len(interactions)} 个嫌疑地址", expanded=False):
                            st.caption(f"**跳板身份判定**: {identity}")
                            detail_rows = []
                            for input_addr, txs in interactions.items():
                                for tx in txs[:3]:
                                    detail_rows.append({"涉案充提地址": input_addr, "交互时间": tx["时间"], "资金动作": tx["方向"], "涉及金额": tx["金额"]})
                            st.dataframe(pd.DataFrame(detail_rows), use_container_width=True, hide_index=True)
                else:
                    st.success("✅ 交叉比对完毕：未发现这些充提地址在近期与非交易所的中间地址发生过资金交集，同源嫌疑较低。")

                st.divider()
                st.subheader("🏦 嫌疑群组底层资产一览表")
                res_df = pd.DataFrame(results)
                st.dataframe(res_df, use_container_width=True, hide_index=True)

# -------------------------- TAB 3: 预警设置 (占位) --------------------------
with tab3:
    st.info("🚨 此功能需要挂载持久化数据库与后台定时任务引擎 (如 Redis + Celery)。当前为轻量级免安装模式，预警网关暂未激活。")