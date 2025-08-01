#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
龙门吊流畅度计算程序 (V6 - UI数据导出版本)
"""

import pandas as pd
import os
from datetime import datetime
import numpy as np
import json  # ★★★ 新增：导入json库，用于生成JSON文件 ★★★

# ========== 全局参数 ==========
UNIT_SLICE_TIME_SECONDS = 1800


# ========== 核心计算函数 (无任何变动) ==========
# ... (这里省略了所有 calculate_... 函数，因为它们完全没有变化)
def calculate_distribution_score(df):
    """指标1: 区栏分布评分"""
    # ... (代码不变)
    print(f"\n指标1详细分析：")
    df_calc = df.copy()

    df_calc['planned_work_order'] = pd.to_numeric(df.get('planned_work_order'), errors='coerce').fillna(99999)
    df_calc['instruction_activation_time'] = pd.to_datetime(df.get('instruction_activation_time'),
                                                            errors='coerce').fillna(pd.Timestamp.max)

    df_calc = df_calc.dropna(subset=['area', 'slot', '发箱设备', '收箱设备', '指令类型'])
    if df_calc.empty:
        print("⚠️ 指标1: 缺少核心的区、栏或设备信息。")
        return pd.DataFrame()

    results = []
    for (area, slot), group in df_calc.groupby(['area', 'slot']):
        group = group.copy()
        group = group.sort_values(by=["instruction_activation_time", "planned_work_order"])
        group['sequence'] = group.groupby(["instruction_activation_time", "planned_work_order"],
                                          sort=False).ngroup().rank(method="min").astype(int)
        group['work_score'] = (1 - (group['sequence'] - 1) * 0.01).clip(lower=0)
        group['龙门吊名称'] = np.where(group['指令类型'] == 'L', group['发箱设备'], group['收箱设备'])
        results.append({
            'area': area, 'slot': slot, 'work_score': round(group['work_score'].sum(), 2),
            'gantry_count': group['龙门吊名称'].nunique(),
            'gantry_list': str(sorted([str(g) for g in group['龙门吊名称'].unique()]))
        })

    if not results: return pd.DataFrame()

    zone_df = pd.DataFrame(results).sort_values(by="work_score", ascending=False).reset_index(drop=True)

    def assign_priority(row, total):
        rank_percentage = row.name / total if total > 0 else 0
        if rank_percentage < 0.2:
            return "高"
        elif rank_percentage < 0.6:
            return "中"
        else:
            return "低"

    def config_score(priority, cranes):
        cranes = min(cranes, 2)
        if priority == "高":
            return {2: 2, 1: 1, 0: -2}.get(cranes, -2)
        elif priority == "中":
            return {2: 1, 1: 2, 0: -1}.get(cranes, 1)
        else:
            return {2: -2, 1: -1, 0: 1}.get(cranes, -2)

    zone_df["priority_level"] = zone_df.apply(lambda row: assign_priority(row, len(zone_df)), axis=1)
    zone_df["config_score"] = zone_df.apply(lambda row: config_score(row["priority_level"], row["gantry_count"]),
                                            axis=1)

    print(f"指标1总评分（配置合理性总分）：{zone_df['config_score'].sum()}分")
    return zone_df


def calculate_operation_ability(df):
    """指标2: 设备作业能力 (秒/箱)"""
    print(f"\n指标2详细分析：")
    required_cols = ['发箱设备', '收箱设备', '指令类型', 'container_dispatch_time', 'receipt_time',
                     'truck_arrival_time', 'RTG_arrival_time', 'RTG_wait_time']
    if not all(col in df.columns for col in required_cols):
        print("⚠️ 指标2: 缺少计算作业能力所需的列。")
        return {}

    df_calc = df.copy()
    for col in ['container_dispatch_time', 'receipt_time', 'truck_arrival_time', 'RTG_arrival_time']:
        df_calc[col] = pd.to_datetime(df_calc[col], errors='coerce')
    df_calc['RTG_wait_time'] = pd.to_numeric(df_calc['RTG_wait_time'], errors='coerce')

    df_calc = df_calc[df_calc['指令类型'].isin(['L', 'U'])]
    df_calc.dropna(subset=required_cols, inplace=True)

    df_calc['each_work_time'] = np.nan
    mask_L = df_calc['指令类型'] == 'L'
    df_calc.loc[mask_L & (df_calc['RTG_wait_time'] >= 0), 'each_work_time'] = (
            df_calc['container_dispatch_time'] - df_calc['truck_arrival_time']).dt.total_seconds()
    df_calc.loc[mask_L & (df_calc['RTG_wait_time'] < 0), 'each_work_time'] = (
            df_calc['container_dispatch_time'] - df_calc['RTG_arrival_time']).dt.total_seconds()
    mask_U = df_calc['指令类型'] == 'U'
    df_calc.loc[mask_U & (df_calc['RTG_wait_time'] >= 0), 'each_work_time'] = (
            df_calc['receipt_time'] - df_calc['truck_arrival_time']).dt.total_seconds()
    df_calc.loc[mask_U & (df_calc['RTG_wait_time'] < 0), 'each_work_time'] = (
            df_calc['receipt_time'] - df_calc['RTG_arrival_time']).dt.total_seconds()

    df_calc = df_calc[df_calc['each_work_time'] > 0]
    df_calc['龙门吊名称'] = np.where(df_calc['指令类型'] == 'L', df_calc['发箱设备'], df_calc['收箱设备'])

    if df_calc.empty: return {}

    ability_stats = df_calc.groupby('龙门吊名称')['each_work_time'].agg(['sum', 'count']).reset_index()
    ability_stats['作业能力_秒/箱'] = ability_stats['sum'] / ability_stats['count']

    print(f"本切片计算出的能力: \n{ability_stats}")

    return pd.Series(ability_stats['作业能力_秒/箱'].values, index=ability_stats['龙门吊名称']).to_dict()


def calculate_saturation_score(remaining_tasks_count, device_abilities_sec):
    """指标3: 饱和时间及评分"""
    print(f"\n指标3详细分析：")
    saturation_results = {}

    if not remaining_tasks_count:
        print("指标3: 没有待处理的龙门吊任务，无需计算饱和度。")
        return {}

    print(f"待处理任务数: {remaining_tasks_count}")
    print(f"当前已知综合能力: {device_abilities_sec}")

    for device, count in remaining_tasks_count.items():
        ability = device_abilities_sec.get(device)
        score = np.nan
        saturation_ratio = np.nan

        if ability and ability > 0:
            saturation_ratio = (count * ability) / UNIT_SLICE_TIME_SECONDS
            if saturation_ratio < 1:
                score = -1
            elif 1 <= saturation_ratio <= 3:
                score = 2
            else:
                score = -2
        else:
            print(f"  - 龙门吊 {device} 的作业能力未知，无法计算饱和度。")

        saturation_results[device] = {
            'remaining_tasks': count,
            'saturation_ratio': round(saturation_ratio, 2) if not np.isnan(saturation_ratio) else np.nan,
            'saturation_score': score
        }

    return saturation_results


def calculate_indicator4_gantry_waiting_time(df):
    """指标4: 平均龙门吊等待时间"""
    print(f"\n指标4详细分析：")
    required_columns = ['gantry_id', 'RTG_wait_time', '指令类型']
    if not all(col in df.columns for col in required_columns): return {'total_score': 0}

    df_calc = df.copy()
    df_calc['RTG_wait_time'] = pd.to_numeric(df_calc['RTG_wait_time'], errors='coerce')

    # 只获取有正值RTG_wait_time的有效龙门吊
    valid_data = df_calc[
        (df_calc['指令类型'].isin(['L', 'U'])) &
        (df_calc['RTG_wait_time'] > 0)
        ].dropna(subset=['RTG_wait_time'])

    if valid_data.empty:
        return {'total_score': 0, 'gantry_scores': {}}

    valid_gantries = sorted([str(g) for g in valid_data['gantry_id'].unique()])
    gantry_scores = {}

    for gantry in valid_gantries:
        gantry_data = valid_data[valid_data['gantry_id'] == gantry]
        avg_wait_minutes = gantry_data['RTG_wait_time'].mean() / 60
        if avg_wait_minutes <= 2:
            score = 1
        elif 2 < avg_wait_minutes <= 4:
            score = 0
        else:
            score = -1
        gantry_scores[gantry] = score

    return {'total_score': sum(gantry_scores.values()), 'gantry_scores': gantry_scores}


def calculate_truck_waiting_indicator(df_original):
    """集卡指标1: 龙门吊等待集卡的平均时间"""
    print(f"\n集卡指标1详细分析：")

    # 检查是否存在RTG等集卡时间列
    if 'RTG等集卡时间' not in df_original.columns:
        print("⚠️ 集卡指标1: 缺少'RTG等集卡时间'列。")
        return {'avg_wait_minutes': 0, 'score': 0, 'count': 0}

    # 将RTG等集卡时间转换为数值
    df_calc = df_original.copy()
    df_calc['RTG等集卡时间'] = pd.to_numeric(df_calc['RTG等集卡时间'], errors='coerce')

    # 筛选小于0的值（负值表示龙门吊等集卡）
    negative_wait_times = df_calc[df_calc['RTG等集卡时间'] < 0]['RTG等集卡时间']

    if negative_wait_times.empty:
        print("集卡指标1: 没有负值的RTG等集卡时间，无需计算。")
        return {'avg_wait_minutes': 0, 'score': 0, 'count': 0}

    # 计算平均等待时间：负值累加后取绝对值，再除以数量
    total_negative_wait = negative_wait_times.sum()  # 负值的总和
    avg_wait_seconds = abs(total_negative_wait) / len(negative_wait_times)  # 取绝对值后的平均
    avg_wait_minutes = avg_wait_seconds / 60  # 转换为分钟

    # 评分规则
    if avg_wait_minutes <= 5:
        score = 1  # 协调合理
    elif 5 < avg_wait_minutes <= 8:
        score = 0  # 略显延迟
    else:
        score = -1  # 显著延误

    print(f"负值RTG等集卡时间的记录数: {len(negative_wait_times)}")
    print(f"平均等待时间: {avg_wait_minutes:.2f}分钟")
    print(f"集卡指标1评分: {score}")

    return {
        'avg_wait_minutes': round(avg_wait_minutes, 2),
        'score': score,
        'count': len(negative_wait_times)
    }


def calculate_truck_indicator2_avg_stay_time(df_original):
    """集卡指标2: 平均停留时间"""
    print(f"\n集卡指标2详细分析：")

    # 检查是否存在必要的列
    required_columns = ['码头面停车时间', '场地停车时间', '指令类型']
    missing_columns = [col for col in required_columns if col not in df_original.columns]
    if missing_columns:
        print(f"⚠️ 集卡指标2: 缺少列 {missing_columns}。")
        return {'avg_stay_minutes': 0, 'score': 0, 'count': 0}

    # 筛选L和U类型的记录
    df_calc = df_original[df_original['指令类型'].isin(['L', 'U'])].copy()

    if df_calc.empty:
        print("集卡指标2: 没有L或U类型的记录。")
        return {'avg_stay_minutes': 0, 'score': 0, 'count': 0}

    # 将停车时间转换为数值
    df_calc['码头面停车时间'] = pd.to_numeric(df_calc['码头面停车时间'], errors='coerce')
    df_calc['场地停车时间'] = pd.to_numeric(df_calc['场地停车时间'], errors='coerce')

    # 计算每个集卡的静止时间（码头面停车时间 + 场地停车时间）
    df_calc['静止时间'] = df_calc['码头面停车时间'].fillna(0) + df_calc['场地停车时间'].fillna(0)

    # 筛选静止时间大于0的记录（有停车记录的集卡）
    valid_records = df_calc[df_calc['静止时间'] > 0]

    if valid_records.empty:
        print("集卡指标2: 没有有效的停车记录。")
        return {'avg_stay_minutes': 0, 'score': 0, 'count': 0}

    # 计算平均停留时间（秒转分钟）
    total_stay_seconds = valid_records['静止时间'].sum()
    truck_count = len(valid_records)  # 有停车记录的集卡数
    avg_stay_seconds = total_stay_seconds / truck_count
    avg_stay_minutes = avg_stay_seconds / 60

    # 评分规则
    if avg_stay_minutes <= 2:
        score = 1  # 理想状态
    elif 2 < avg_stay_minutes <= 5:
        score = 0  # 允许延迟
    else:
        score = -1  # 显著延误

    print(f"有停车记录的集卡数: {truck_count}")
    print(f"平均停留时间: {avg_stay_minutes:.2f}分钟")
    print(f"集卡指标2评分: {score}")

    return {
        'avg_stay_minutes': round(avg_stay_minutes, 2),
        'score': score,
        'count': truck_count
    }


def calculate_quay_crane_indicator1(df_original):
    """桥吊指标1: 平均桥吊等待时间 (带诊断输出)"""
    print("\n[诊断] ===> 开始执行 桥吊指标1 计算...")

    # 检查是否存在必要的列
    required_columns = ['桥吊等集卡耗时', '发箱设备', '收箱设备', '指令类型']
    missing_columns = [col for col in required_columns if col not in df_original.columns]
    if missing_columns:
        print(f"[诊断] 失败: 缺少必要的列 {missing_columns}。计算中止。")
        return {'gantry_scores': {}, 'total_score': 0}

    print("[诊断] 步骤 1/5: 所有必需列都存在。")

    # 筛选L和U类型的记录
    df_calc = df_original[df_original['指令类型'].isin(['L', 'U'])].copy()

    if df_calc.empty:
        print("[诊断] 失败: 筛选'L'和'U'类型后，没有记录了。计算中止。")
        return {'gantry_scores': {}, 'total_score': 0}

    print(f"[诊断] 步骤 2/5: 筛选'L'和'U'后，剩下 {len(df_calc)} 条记录。")

    # 根据指令类型获取桥吊ID
    # L型: 桥吊收箱 (从龙门吊到桥吊), U型: 桥吊发箱 (从桥吊到龙门吊)
    df_calc['桥吊ID'] = np.where(df_calc['指令类型'] == 'L', df_calc['收箱设备'], df_calc['发箱设备'])

    # 筛选桥吊（QC开头的设备）
    df_calc = df_calc[df_calc['桥吊ID'].astype(str).str.startswith('QC')]

    if df_calc.empty:
        print("[诊断] 失败: 筛选以'QC'开头的设备后，没有记录了。计算中止。")
        return {'gantry_scores': {}, 'total_score': 0}

    print(f"[诊断] 步骤 3/5: 找到 {len(df_calc)} 条与QC设备相关的记录。")

    # 将桥吊等集卡耗时转换为数值
    df_calc['桥吊等集卡耗时'] = pd.to_numeric(df_calc['桥吊等集卡耗时'], errors='coerce')

    print("[诊断] 步骤 4/5: '桥吊等集卡耗时' 列已强制转换为数值。")
    print("[诊断] 转换后的数据预览 (前5条):")
    print(df_calc[['桥吊ID', '桥吊等集卡耗时']].head())

    # 只保留正值的等待时间
    valid_data = df_calc[df_calc['桥吊等集卡耗时'] > 0]

    if valid_data.empty:
        print("[诊断] 失败: 筛选 '桥吊等集卡耗时' > 0 的记录后，没有找到任何有效数据。计算中止。")
        print("[诊断] 可能的原因是所有QC的等待时间都是0、空值或文本。")
        return {'gantry_scores': {}, 'total_score': 0}

    print(f"[诊断] 步骤 5/5: 成功! 找到 {len(valid_data)} 条拥有正等待时间的有效记录。")
    print("[诊断] <=== 桥吊指标1 计算正常结束，正在汇总...")

    # (后面的计算代码保持不变)
    valid_cranes = sorted([str(c) for c in valid_data['桥吊ID'].unique()])
    crane_scores = {}

    for crane in valid_cranes:
        crane_data = valid_data[valid_data['桥吊ID'] == crane]
        avg_wait_seconds = crane_data['桥吊等集卡耗时'].mean()
        avg_wait_minutes = avg_wait_seconds / 60

        if avg_wait_minutes <= 0:
            score = 1
        elif 0 < avg_wait_minutes <= 3:
            score = 0
        else:
            score = -1

        crane_scores[crane] = {
            'avg_wait_minutes': round(avg_wait_minutes, 2),
            'score': score,
            'count': len(crane_data)
        }

    total_score = sum(cs['score'] for cs in crane_scores.values())
    return {'gantry_scores': crane_scores, 'total_score': total_score}


# ========== 辅助类与函数 (无变动) ==========
# ... (这里省略了所有辅助函数，因为它们完全没有变化)
def assign_rtg_device_name(df):
    """筛选龙门吊设备 (以'R'开头)"""
    if df.empty or '指令类型' not in df.columns or '发箱设备' not in df.columns or '收箱设备' not in df.columns:
        return pd.DataFrame()
    df_copy = df.copy()
    df_copy['龙门吊名称'] = np.where(df_copy["指令类型"] == "L", df_copy["发箱设备"], df_copy["收箱设备"]).astype(str)
    return df_copy[df_copy['龙门吊名称'].str.startswith("R")]


class InstructionPool:
    def __init__(self):
        self.pending_instructions = pd.DataFrame()

    def add_instructions(self, df):
        if not df.empty:
            self.pending_instructions = pd.concat([self.pending_instructions, df], ignore_index=True).drop_duplicates(
                subset=['instruction_id'])

    def complete_instructions(self, slice_end_time):
        if self.pending_instructions.empty: return pd.DataFrame()

        for col in ['container_dispatch_time', 'receipt_time']:
            if col in self.pending_instructions.columns:
                self.pending_instructions[col] = pd.to_datetime(self.pending_instructions[col], errors='coerce')

        mask_L_done = (self.pending_instructions['指令类型'] == 'L') & \
                      (self.pending_instructions['container_dispatch_time'].notna()) & \
                      (self.pending_instructions['container_dispatch_time'] < slice_end_time)
        mask_U_done = (self.pending_instructions['指令类型'] == 'U') & \
                      (self.pending_instructions['receipt_time'].notna()) & \
                      (self.pending_instructions['receipt_time'] < slice_end_time)

        completed_mask = mask_L_done | mask_U_done

        completed_df = self.pending_instructions[completed_mask].copy()
        self.pending_instructions = self.pending_instructions[~completed_mask]
        return completed_df

    def get_pending_rtg_tasks(self):
        if self.pending_instructions.empty: return pd.DataFrame()
        return assign_rtg_device_name(self.pending_instructions)


def get_excel_files_in_directory(directory_path):
    """
    使用 os.listdir 确保文件发现和排序机制与程序2一致
    """
    try:
        sorted_filenames = sorted([
            f for f in os.listdir(directory_path)
            if f.startswith("time_slice_") and f.endswith(".xlsx")
        ])
        return [os.path.join(directory_path, f) for f in sorted_filenames]
    except FileNotFoundError:
        print(f"❌ 错误: 文件夹路径不存在 -> {directory_path}")
        return []
    except Exception as e:
        print(f"❌ 在查找文件时发生未知错误: {e}")
        return []


def load_excel_data(file_path):
    try:
        df = pd.read_excel(file_path, dtype=str)
        print(f"文件 {os.path.basename(file_path)} 原始记录数: {len(df)}")
        df.replace('', np.nan, inplace=True)

        # 保存原始数据的副本用于集卡指标计算
        df_original = df.copy()

        column_mapping = {
            '发箱设备': '发箱设备', '收箱设备': '收箱设备', '指令类型': '指令类型',
            '指令ID': 'instruction_id', '集卡到位时间': 'truck_arrival_time',
            '发箱时间': 'container_dispatch_time', '收箱时间': 'receipt_time',
            '区': 'area', '栏': 'slot', '计划作业顺序': 'planned_work_order',
            'RTG等集卡时间': 'RTG_wait_time', 'RTG到位时间': 'RTG_arrival_time',
            '指令激活时间': 'instruction_activation_time'
        }

        df_mapped = pd.DataFrame()
        for original_col, standard_name in column_mapping.items():
            if original_col in df.columns: df_mapped[standard_name] = df[original_col]

        for std_name in column_mapping.values():
            if std_name not in df_mapped:
                df_mapped[std_name] = np.nan

        if 'instruction_id' not in df_mapped or df_mapped['instruction_id'].isnull().all():
            df_mapped['instruction_id'] = [f'ins_{os.path.basename(file_path)}_{i}' for i in range(len(df_mapped))]
        else:
            df_mapped['instruction_id'] = df_mapped['instruction_id'].fillna(
                pd.Series([f'unknown_{os.path.basename(file_path)}_{i}' for i in df_mapped.index]))
            df_mapped['instruction_id'] = df_mapped['instruction_id'].astype(str) + '_' + df_mapped.index.astype(str)
            df_mapped.drop_duplicates(subset=['instruction_id'], inplace=True)

        if '发箱设备' in df_mapped: df_mapped['发箱设备'] = df_mapped['发箱设备'].astype(str)
        if '收箱设备' in df_mapped: df_mapped['收箱设备'] = df_mapped['收箱设备'].astype(str)

        if '发箱设备' in df_mapped and '收箱设备' in df_mapped and '指令类型' in df_mapped:
            df_mapped['gantry_id'] = np.where(df_mapped['指令类型'] == 'L', df_mapped['发箱设备'],
                                              df_mapped['收箱设备'])
        else:
            df_mapped['gantry_id'] = 'UnknownGantry'

        df_mapped = df_mapped[df_mapped['指令类型'].isin(['L', 'U'])]

        time_cols = ['truck_arrival_time', 'container_dispatch_time', 'receipt_time', 'RTG_arrival_time',
                     'instruction_activation_time']
        for col in time_cols:
            if col in df_mapped: df_mapped[col] = pd.to_datetime(df_mapped[col], errors='coerce')

        return df_mapped, df_original
    except Exception as e:
        print(f"❌ 加载文件 {file_path} 时出错: {e}")
        return None, None


# ========== 主流程函数 ==========

def main():
    print("=" * 60)
    print("龙门吊流畅度计算程序 - 批量处理模式 (V6 - UI数据导出版本)")
    print("=" * 60)

    folder_path = input("请输入目标切片文件夹路径：").strip().strip('"')
    if not os.path.isdir(folder_path):
        print(f"❌ 路径无效: '{folder_path}' 不是一个文件夹。")
        return

    excel_files = get_excel_files_in_directory(folder_path)
    if not excel_files:
        print(f"❌ 在 '{folder_path}' 目录中未找到任何以 'time_slice_' 开头并以 '.xlsx' 结尾的Excel文件。")
        return

    print(f"\n📁 找到 {len(excel_files)} 个匹配的Excel文件，准备处理...")

    global_instruction_pool = InstructionPool()
    device_ability_dict = {}
    successful_results = []

    for number, excel_file in enumerate(excel_files):
        print(f"\n{'=' * 25} 处理文件 {number + 1}/{len(excel_files)}: {os.path.basename(excel_file)} {'=' * 25}")

        result = load_excel_data(excel_file)
        if result is None: continue
        df, df_original = result
        if df is None or df.empty: continue

        df_for_pool = df.dropna(subset=["指令类型", "发箱设备", "收箱设备", "RTG_wait_time"])
        global_instruction_pool.add_instructions(df_for_pool)

        basename = os.path.splitext(os.path.basename(excel_file))[0]
        try:
            start_time_str = basename.split("_to_")[0].replace("time_slice_", "")
            slice_start_time = datetime.strptime(start_time_str, "%Y%m%d_%H%M%S")
            slice_end_time = slice_start_time + pd.Timedelta(seconds=UNIT_SLICE_TIME_SECONDS)
        except (IndexError, ValueError) as e:
            print(f"⚠️ 无法从文件名解析时间，将无法准确处理指令池: {e}")
            continue

        print(f"当前切片时间: {slice_start_time} to {slice_end_time}")
        print(f"处理前指令池中有 {len(global_instruction_pool.pending_instructions)} 条指令。")

        current_completed_df = global_instruction_pool.complete_instructions(slice_end_time)
        print(
            f"本切片完成 {len(current_completed_df)} 条指令，指令池剩余 {len(global_instruction_pool.pending_instructions)} 条。")

        distribution_df = calculate_distribution_score(df)

        rtg_completed_df = assign_rtg_device_name(current_completed_df)
        current_abilities = calculate_operation_ability(rtg_completed_df)

        for gantry, ability in current_abilities.items():
            old_ability = device_ability_dict.get(gantry)
            device_ability_dict[gantry] = (old_ability + ability) / 2 if old_ability is not None else ability

        pending_rtg_tasks = global_instruction_pool.get_pending_rtg_tasks()
        if not pending_rtg_tasks.empty:
            remaining_tasks_count = pending_rtg_tasks['龙门吊名称'].value_counts().to_dict()
        else:
            remaining_tasks_count = {}

        saturation_results = calculate_saturation_score(remaining_tasks_count, device_ability_dict)

        valid_saturation_scores = [res['saturation_score'] for res in saturation_results.values() if
                                   not np.isnan(res['saturation_score'])]
        total_saturation_score = sum(valid_saturation_scores)

        indicator4_result = calculate_indicator4_gantry_waiting_time(df)

        truck_indicator1_result = calculate_truck_waiting_indicator(df_original)
        truck_indicator2_result = calculate_truck_indicator2_avg_stay_time(df_original)
        quay_crane_indicator1_result = calculate_quay_crane_indicator1(df_original)

        result = {
            'success': True, 'source_file': excel_file,
            'distribution_df': distribution_df,
            'distribution_score': distribution_df['config_score'].sum() if not distribution_df.empty else 0,
            'operation_abilities': current_abilities,
            'global_abilities': device_ability_dict.copy(),
            'saturation_results': saturation_results,
            'total_saturation_score': total_saturation_score,
            'indicator4_result': indicator4_result,
            'truck_indicator1_result': truck_indicator1_result,
            'truck_indicator2_result': truck_indicator2_result,
            'quay_crane_indicator1_result': quay_crane_indicator1_result
        }
        successful_results.append(result)

    if successful_results:
        folder_name = os.path.basename(os.path.normpath(folder_path))
        output_path = os.path.join(folder_path,
                                   f"{folder_name}_流畅度计算报告_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx")

        # ★★★ 核心修改部分：调用新的JSON导出函数，而不是旧的Excel导出函数 ★★★
        export_data_for_ui(successful_results, output_path)
    else:
        print("\n所有文件均未能成功处理，未生成报告。")

    print(f"\n{'=' * 28} 全部处理完成 {'=' * 28}")


# ========== 导出函数 ==========

def export_data_for_ui(all_results, output_path):
    """
    ★★★ 新增的函数 ★★★
    将所有计算结果打包成一个JSON文件，专供前端UI使用。
    """
    print(f"\n📁 正在为UI生成JSON数据文件...")

    ui_data = []

    for result in all_results:
        slice_name = os.path.basename(result['source_file'])

        # 1. 提取KPI汇总数据
        kpis = {
            'rtg_distribution_score': result.get('distribution_score', 0),
            'rtg_saturation_score': result.get('total_saturation_score', 0),
            'rtg_wait_time_score': result.get('indicator4_result', {}).get('total_score', 0),
            'truck_wait_score': result.get('truck_indicator1_result', {}).get('score', 0),
            'truck_stay_score': result.get('truck_indicator2_result', {}).get('score', 0),
            'qc_wait_score': result.get('quay_crane_indicator1_result', {}).get('total_score', 0)
        }

        # 2. 提取堆场区栏数据 (指标1)
        yard_blocks = []
        dist_df = result.get('distribution_df')
        if dist_df is not None and not dist_df.empty:
            yard_blocks = dist_df.to_dict('records')

        # 3. 龙门吊(RTG)数据已移除

        # 4. 提取桥吊(QC)的详细数据
        qc_cranes = []
        qc_info = result.get('quay_crane_indicator1_result', {}).get('gantry_scores', {})
        for qc_id, details in qc_info.items():
            qc_cranes.append({
                'id': qc_id,
                'avg_wait_minutes': details.get('avg_wait_minutes'),
                'score': details.get('score'),
                'count': details.get('count'),
                # 注意：同样使用随机坐标作为占位符
                'x': np.random.randint(50, 750),
                'y': np.random.randint(50, 100)
            })

        # 5. 组装成一个时间切片的完整数据
        slice_data = {
            'slice_name': slice_name,
            'kpis': kpis,
            'yard_blocks': yard_blocks,
            'qc_cranes': qc_cranes
        }
        ui_data.append(slice_data)

    # 确保输出路径是 .json
    json_output_path = os.path.join(os.path.dirname(output_path), "data.json")

    try:
        with open(json_output_path, 'w', encoding='utf-8') as f:
            # 使用np.nan_to_num处理NaN值，因为JSON不支持NaN
            # 自定义一个转换函数来处理非序列化的数据类型
            def default_converter(o):
                if isinstance(o, (np.integer, np.floating, np.bool_)):
                    return o.item()
                elif pd.isna(o):
                    return None  # 将Pandas的NaT或NaN转换成JSON的null
                raise TypeError(f"Object of type {o.__class__.__name__} is not JSON serializable")

            json.dump(ui_data, f, ensure_ascii=False, indent=4, default=default_converter)
        print(f"✅ UI数据文件已成功导出到: {json_output_path}")
    except Exception as e:
        print(f"❌ 导出JSON文件时出错: {e}")


if __name__ == "__main__":
    main()