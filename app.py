#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
港口流畅度可视化Web应用
"""

from flask import Flask, render_template, request, jsonify, send_file
import os
import json
from datetime import datetime
from werkzeug.utils import secure_filename
import pandas as pd
import numpy as np
from main import (
    calculate_distribution_score,
    calculate_operation_ability,
    calculate_saturation_score,
    calculate_indicator4_gantry_waiting_time,
    calculate_truck_waiting_indicator,
    calculate_truck_indicator2_avg_stay_time,
    calculate_quay_crane_indicator1,
    assign_rtg_device_name,
    InstructionPool,
    load_excel_data,
    UNIT_SLICE_TIME_SECONDS
)

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max file size
app.config['UPLOAD_FOLDER'] = 'uploads'

# 确保上传文件夹存在
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
os.makedirs('static', exist_ok=True)

ALLOWED_EXTENSIONS = {'xlsx', 'xls'}

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

@app.route('/')
def index():
    """渲染主页"""
    return render_template('index.html')

@app.route('/upload', methods=['POST'])
def upload_files():
    """处理上传的Excel文件并计算KPI"""
    if 'files' not in request.files:
        return jsonify({'error': '没有上传文件'}), 400
    
    files = request.files.getlist('files')
    if not files or files[0].filename == '':
        return jsonify({'error': '请选择至少一个文件'}), 400
    
    # 保存上传的文件
    uploaded_files = []
    for file in files:
        if file and allowed_file(file.filename):
            filename = secure_filename(file.filename)
            filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
            file.save(filepath)
            uploaded_files.append(filepath)
    
    if not uploaded_files:
        return jsonify({'error': '没有有效的Excel文件'}), 400
    
    # 处理文件并计算KPI
    try:
        results = process_excel_files(uploaded_files)
        
        # 生成JSON数据
        ui_data = generate_ui_data(results)
        
        # 保存到static目录供前端访问
        json_path = os.path.join('static', 'data.json')
        with open(json_path, 'w', encoding='utf-8') as f:
            json.dump(ui_data, f, ensure_ascii=False, indent=4, default=str)
        
        # 清理上传的文件
        for filepath in uploaded_files:
            os.remove(filepath)
        
        return jsonify({
            'success': True,
            'message': f'成功处理 {len(uploaded_files)} 个文件',
            'data_url': '/static/data.json'
        })
    
    except Exception as e:
        # 出错时清理文件
        for filepath in uploaded_files:
            if os.path.exists(filepath):
                os.remove(filepath)
        return jsonify({'error': f'处理文件时出错: {str(e)}'}), 500

@app.route('/data.json')
def get_data():
    """返回最新的数据JSON文件"""
    json_path = os.path.join('static', 'data.json')
    if os.path.exists(json_path):
        return send_file(json_path)
    else:
        # 如果没有数据，返回示例数据
        return jsonify([{
            'slice_name': '示例数据',
            'kpis': {
                'rtg_distribution_score': 0,
                'rtg_saturation_score': 0,
                'rtg_wait_time_score': 0,
                'truck_wait_score': 0,
                'truck_stay_score': 0,
                'qc_wait_score': 0
            },
            'yard_blocks': [],
            'qc_cranes': []
        }])

@app.route('/port_layout.png')
def get_port_layout():
    """返回港口布局图"""
    if os.path.exists('port_layout.png'):
        return send_file('port_layout.png')
    else:
        # 返回一个占位图片或404
        return '', 404

def process_excel_files(file_paths):
    """处理Excel文件列表，返回计算结果"""
    global_instruction_pool = InstructionPool()
    device_ability_dict = {}
    successful_results = []
    
    # 按文件名排序以确保时间顺序
    sorted_files = sorted(file_paths)
    
    for excel_file in sorted_files:
        result = load_excel_data(excel_file)
        if result is None:
            continue
        
        df, df_original = result
        if df is None or df.empty:
            continue
        
        # 处理数据（复用main.py的逻辑）
        df_for_pool = df.dropna(subset=["指令类型", "发箱设备", "收箱设备", "RTG_wait_time"])
        global_instruction_pool.add_instructions(df_for_pool)
        
        basename = os.path.splitext(os.path.basename(excel_file))[0]
        try:
            start_time_str = basename.split("_to_")[0].replace("time_slice_", "")
            slice_start_time = datetime.strptime(start_time_str, "%Y%m%d_%H%M%S")
            slice_end_time = slice_start_time + pd.Timedelta(seconds=UNIT_SLICE_TIME_SECONDS)
        except:
            continue
        
        current_completed_df = global_instruction_pool.complete_instructions(slice_end_time)
        
        # 计算各项指标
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
            'success': True,
            'source_file': excel_file,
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
    
    return successful_results

def generate_ui_data(all_results):
    """生成前端UI所需的数据格式"""
    ui_data = []
    
    for result in all_results:
        slice_name = os.path.basename(result['source_file'])
        
        # 提取KPI数据
        kpis = {
            'rtg_distribution_score': result.get('distribution_score', 0),
            'rtg_saturation_score': result.get('total_saturation_score', 0),
            'rtg_wait_time_score': result.get('indicator4_result', {}).get('total_score', 0),
            'truck_wait_score': result.get('truck_indicator1_result', {}).get('score', 0),
            'truck_stay_score': result.get('truck_indicator2_result', {}).get('score', 0),
            'qc_wait_score': result.get('quay_crane_indicator1_result', {}).get('total_score', 0)
        }
        
        # 提取堆场区栏数据
        yard_blocks = []
        dist_df = result.get('distribution_df')
        if dist_df is not None and not dist_df.empty:
            yard_blocks = dist_df.to_dict('records')
        
        # 提取桥吊数据
        qc_cranes = []
        qc_info = result.get('quay_crane_indicator1_result', {}).get('gantry_scores', {})
        for qc_id, details in qc_info.items():
            qc_cranes.append({
                'id': qc_id,
                'avg_wait_minutes': details.get('avg_wait_minutes'),
                'score': details.get('score'),
                'count': details.get('count'),
                'x': np.random.randint(50, 750),
                'y': np.random.randint(50, 100)
            })
        
        slice_data = {
            'slice_name': slice_name,
            'kpis': kpis,
            'yard_blocks': yard_blocks,
            'qc_cranes': qc_cranes
        }
        ui_data.append(slice_data)
    
    return ui_data

if __name__ == '__main__':
    # 在生产环境中应该使用gunicorn等WSGI服务器
    # 这里仅用于开发测试
    app.run(host='0.0.0.0', port=8000, debug=True)