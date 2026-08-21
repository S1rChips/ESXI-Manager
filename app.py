import ssl
import time
import threading
from datetime import datetime, timedelta
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify, g
from pyVim import connect
from pyVmomi import vim
import json

app = Flask(__name__)
app.secret_key = 'change-me-in-production-2024'
app.permanent_session_lifetime = timedelta(hours=2)

# Cache برای ذخیره session های فعال
session_cache = {}
session_lock = threading.Lock()

# ---------- مدیریت Session ----------
def get_esxi_connection():
    """اتصال به ESXi با استفاده از cache"""
    if 'esxi_ip' not in session:
        return None
    
    cache_key = f"{session['esxi_ip']}_{session['esxi_user']}"
    
    # بررسی cache
    if cache_key in session_cache:
        si = session_cache[cache_key]
        try:
            # تست اتصال
            si.content.sessionManager.currentSession
            return si
        except:
            # اگر session منقضی شده، حذف از cache
            session_cache.pop(cache_key, None)
    
    # اتصال جدید
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        
        si = connect.SmartConnect(
            host=session['esxi_ip'],
            user=session['esxi_user'],
            pwd=session['esxi_pass'],
            sslContext=context
        )
        
        # ذخیره در cache
        session_cache[cache_key] = si
        return si
    except Exception as e:
        print(f"Connection error: {e}")
        return None

def disconnect_all_sessions():
    """قطع تمام session ها"""
    for key, si in session_cache.items():
        try:
            connect.Disconnect(si)
        except:
            pass
    session_cache.clear()

def wait_for_task(task):
    """انتظار برای اتمام task"""
    while task.info.state == vim.TaskInfo.State.running:
        time.sleep(1)
    return task.info.state == vim.TaskInfo.State.success

# ---------- Decorator برای بررسی ورود ----------
def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'esxi_ip' not in session:
            flash('لطفاً ابتدا وارد شوید', 'warning')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

# ---------- توابع کمکی برای VMware ----------
def get_all_vms(si):
    """دریافت تمام ماشینهای مجازی"""
    content = si.RetrieveContent()
    container = content.viewManager.CreateContainerView(content.rootFolder, [vim.VirtualMachine], True)
    vms = container.view
    container.Destroy()
    return vms

def get_vm_details(vm):
    """دریافت اطلاعات کامل VM"""
    try:
        # اطلاعات پایه
        details = {
            'name': vm.name,
            'power': vm.runtime.powerState,
            'cpu_count': vm.config.hardware.numCPU,
            'memory_mb': vm.config.hardware.memoryMB,
            'guest_id': vm.config.guestId,
            'guest_full_name': vm.config.guestFullName,
            'ip': vm.guest.ipAddress if vm.guest else 'N/A',
            'tools_status': vm.guest.toolsRunningStatus if vm.guest else 'N/A',
            'tools_version': vm.guest.toolsVersion if vm.guest else 'N/A',
            'host_name': vm.guest.hostName if vm.guest else 'N/A',
        }
        
        # آمار مصرف
        if vm.summary.quickStats:
            details['cpu_usage'] = vm.summary.quickStats.overallCpuUsage
            details['memory_usage'] = vm.summary.quickStats.guestMemoryUsage
            details['uptime'] = vm.summary.quickStats.uptimeSeconds
        else:
            details['cpu_usage'] = 0
            details['memory_usage'] = 0
            details['uptime'] = 0
        
        # اطلاعات دیسک
        details['disks'] = []
        if vm.config.hardware.device:
            for device in vm.config.hardware.device:
                if isinstance(device, vim.vm.device.VirtualDisk):
                    details['disks'].append({
                        'label': device.deviceInfo.label,
                        'capacity_gb': round(device.capacityInKB / (1024 * 1024), 2),
                        'thin': device.backing.thinProvisioned if hasattr(device.backing, 'thinProvisioned') else False
                    })
        
        # اطلاعات شبکه
        details['networks'] = []
        if vm.config.hardware.device:
            for device in vm.config.hardware.device:
                if isinstance(device, vim.vm.device.VirtualEthernetCard):
                    details['networks'].append({
                        'name': device.deviceInfo.label,
                        'mac': device.macAddress,
                        'connected': device.connectable.connected,
                        'network': device.backing.network.name if device.backing and hasattr(device.backing, 'network') else 'N/A'
                    })
        
        return details
    except Exception as e:
        print(f"Error getting VM details: {e}")
        return {'name': vm.name, 'error': str(e)}

def get_host_info(si):
    """دریافت اطلاعات هاست"""
    content = si.RetrieveContent()
    hosts = []
    
    # دریافت هاستها
    container = content.viewManager.CreateContainerView(content.rootFolder, [vim.HostSystem], True)
    host_systems = container.view
    container.Destroy()
    
    for host in host_systems:
        host_info = {
            'name': host.name,
            'status': host.summary.runtime.connectionState,
            'power': host.summary.runtime.powerState,
            'cpu_model': host.summary.hardware.cpuModel,
            'cpu_cores': host.summary.hardware.numCpuCores,
            'cpu_threads': host.summary.hardware.numCpuThreads,
            'cpu_mhz': host.summary.hardware.cpuMhz,
            'cpu_usage': host.summary.quickStats.overallCpuUsage,
            'memory_total': round(host.summary.hardware.memorySize / (1024**3), 2),
            'memory_usage': round(host.summary.quickStats.overallMemoryUsage / 1024, 2),
            'uptime': host.summary.quickStats.uptime,
            'vendor': host.summary.hardware.vendor,
            'model': host.summary.hardware.model,
        }
        
        # اطلاعات Datastore ها
        host_info['datastores'] = []
        if host.datastore:
            for ds in host.datastore:
                ds_info = {
                    'name': ds.name,
                    'capacity': round(ds.summary.capacity / (1024**3), 2),
                    'free_space': round(ds.summary.freeSpace / (1024**3), 2),
                    'type': ds.summary.type,
                }
                host_info['datastores'].append(ds_info)
        
        # اطلاعات شبکه
        host_info['networks'] = []
        if host.network:
            for net in host.network:
                host_info['networks'].append({
                    'name': net.name,
                    'type': type(net).__name__
                })
        
        hosts.append(host_info)
    
    return hosts

def get_datastore_info(si):
    """دریافت اطلاعات کامل Datastore ها"""
    content = si.RetrieveContent()
    container = content.viewManager.CreateContainerView(content.rootFolder, [vim.Datastore], True)
    datastores = container.view
    container.Destroy()
    
    ds_list = []
    for ds in datastores:
        try:
            ds_info = {
                'name': ds.name,
                'capacity_gb': round(ds.summary.capacity / (1024**3), 2),
                'free_gb': round(ds.summary.freeSpace / (1024**3), 2),
                'used_gb': round((ds.summary.capacity - ds.summary.freeSpace) / (1024**3), 2),
                'type': ds.summary.type,
                'accessible': ds.summary.accessible,
                'maintenance_mode': ds.summary.maintenanceMode if hasattr(ds.summary, 'maintenanceMode') else 'N/A',
                'multiple_host_access': ds.summary.multipleHostAccess if hasattr(ds.summary, 'multipleHostAccess') else False,
            }
            
            # درصد استفاده
            if ds.summary.capacity > 0:
                ds_info['usage_percent'] = round(((ds.summary.capacity - ds.summary.freeSpace) / ds.summary.capacity) * 100, 2)
            else:
                ds_info['usage_percent'] = 0
                
            ds_list.append(ds_info)
        except Exception as e:
            print(f"Error getting datastore info: {e}")
    
    return ds_list

def get_network_info(si):
    """دریافت اطلاعات کامل شبکه"""
    content = si.RetrieveContent()
    container = content.viewManager.CreateContainerView(content.rootFolder, [vim.Network], True)
    networks = container.view
    container.Destroy()
    
    net_list = []
    for net in networks:
        net_info = {
            'name': net.name,
            'type': type(net).__name__,
            'accessible': net.summary.accessible if hasattr(net, 'summary') else 'N/A'
        }
        
        # اطلاعات Port Group
        if hasattr(net, 'portKeys'):
            net_info['ports'] = len(net.portKeys)
        else:
            net_info['ports'] = 'N/A'
        
        # اطلاعات VLAN
        if hasattr(net, 'config'):
            if hasattr(net.config, 'defaultPortConfig'):
                if hasattr(net.config.defaultPortConfig, 'vlan'):
                    vlan = net.config.defaultPortConfig.vlan
                    if isinstance(vlan, vim.dvs.VmwareDistributedVirtualSwitch.VlanIdSpec):
                        net_info['vlan'] = vlan.vlanId
                    else:
                        net_info['vlan'] = 'N/A'
        
        net_list.append(net_info)
    
    return net_list

def find_vm(si, name):
    """پیدا کردن VM با نام"""
    for vm in get_all_vms(si):
        if vm.name == name:
            return vm
    return None

def get_templates(si):
    """دریافت VM های Template"""
    templates = []
    for vm in get_all_vms(si):
        if vm.config.template:
            templates.append(vm)
    return templates

# ---------- Routes ----------
@app.route('/')
@login_required
def index():
    """داشبورد اصلی"""
    si = get_esxi_connection()
    if not si:
        flash('خطا در اتصال به ESXi', 'danger')
        return redirect(url_for('login'))
    
    try:
        vms = get_all_vms(si)
        vm_list = []
        for vm in vms:
            if not vm.config.template:  # فقط VM های واقعی
                vm_list.append(get_vm_details(vm))
        
        # آمار کلی
        total_cpu = sum(vm['cpu_usage'] or 0 for vm in vm_list)
        total_memory = sum(vm['memory_usage'] or 0 for vm in vm_list)
        powered_on = sum(1 for vm in vm_list if vm['power'] == 'poweredOn')
        powered_off = sum(1 for vm in vm_list if vm['power'] == 'poweredOff')
        
        # اطلاعات هاست
        hosts = get_host_info(si)
        
        # اطلاعات Datastore
        datastores = get_datastore_info(si)
        
        # اطلاعات شبکه
        networks = get_network_info(si)
        
        return render_template(
            'index.html',
            vms=vm_list,
            hosts=hosts,
            datastores=datastores,
            networks=networks,
            total_cpu=total_cpu,
            total_memory=total_memory,
            powered_on=powered_on,
            powered_off=powered_off,
            total_vms=len(vm_list)
        )
    except Exception as e:
        flash(f'خطا: {e}', 'danger')
        return redirect(url_for('login'))

@app.route('/login', methods=['GET', 'POST'])
def login():
    """صفحه ورود"""
    if request.method == 'POST':
        ip = request.form['ip']
        user = request.form['username']
        pwd = request.form['password']
        
        try:
            # تست اتصال
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            
            si = connect.SmartConnect(host=ip, user=user, pwd=pwd, sslContext=context)
            
            # دریافت اطلاعات هاست
            content = si.RetrieveContent()
            host_info = content.about
            
            # ذخیره در session
            session['esxi_ip'] = ip
            session['esxi_user'] = user
            session['esxi_pass'] = pwd
            session['esxi_version'] = host_info.version
            session['esxi_build'] = host_info.build
            session['esxi_full_name'] = host_info.fullName
            
            # ذخیره در cache
            cache_key = f"{ip}_{user}"
            session_cache[cache_key] = si
            
            flash(f'اتصال موفق - {host_info.fullName}', 'success')
            return redirect(url_for('index'))
        except Exception as e:
            flash(f'اتصال ناموفق: {e}', 'danger')
    
    return render_template('login.html')

@app.route('/logout')
def logout():
    """خروج از سیستم"""
    cache_key = f"{session.get('esxi_ip', '')}_{session.get('esxi_user', '')}"
    if cache_key in session_cache:
        try:
            connect.Disconnect(session_cache[cache_key])
        except:
            pass
        session_cache.pop(cache_key, None)
    
    session.clear()
    flash('با موفقیت خارج شدید', 'info')
    return redirect(url_for('login'))

@app.route('/vm/<name>')
@login_required
def vm_detail(name):
    """جزئیات VM"""
    si = get_esxi_connection()
    if not si:
        return redirect(url_for('login'))
    
    vm = find_vm(si, name)
    if not vm:
        flash('ماشین مجازی پیدا نشد', 'danger')
        return redirect(url_for('index'))
    
    details = get_vm_details(vm)
    return render_template('vm_detail.html', vm=details)

@app.route('/vm/create', methods=['GET', 'POST'])
@login_required
def create_vm():
    """ساخت VM جدید"""
    si = get_esxi_connection()
    if not si:
        return redirect(url_for('login'))
    
    if request.method == 'POST':
        name = request.form['name']
        template_name = request.form['template']
        datastore_name = request.form['datastore']
        network_name = request.form['network']
        cpu_count = int(request.form.get('cpu_count', 2))
        memory_mb = int(request.form.get('memory_mb', 4096))
        
        try:
            # پیدا کردن template
            template_vm = find_vm(si, template_name)
            if not template_vm:
                flash('Template پیدا نشد', 'danger')
                return redirect(url_for('create_vm'))
            
            # پیدا کردن datastore
            content = si.RetrieveContent()
            datastore = None
            container = content.viewManager.CreateContainerView(content.rootFolder, [vim.Datastore], True)
            for ds in container.view:
                if ds.name == datastore_name:
                    datastore = ds
                    break
            container.Destroy()
            
            # پیدا کردن network
            network = None
            container = content.viewManager.CreateContainerView(content.rootFolder, [vim.Network], True)
            for net in container.view:
                if net.name == network_name:
                    network = net
                    break
            container.Destroy()
            
            if not datastore or not network:
                flash('Datastore یا Network پیدا نشد', 'danger')
                return redirect(url_for('create_vm'))
            
            # ساخت CloneSpec
            relocate_spec = vim.vm.RelocateSpec()
            relocate_spec.datastore = datastore
            
            # تنظیمات سختافزاری
            config_spec = vim.vm.ConfigSpec()
            config_spec.numCPUs = cpu_count
            config_spec.memoryMB = memory_mb
            
            clone_spec = vim.vm.CloneSpec(
                powerOn=True,
                template=False,
                location=relocate_spec,
                config=config_spec
            )
            
            # اجرای Clone
            task = template_vm.Clone(
                folder=template_vm.parent,
                name=name,
                spec=clone_spec
            )
            
            if wait_for_task(task):
                # اتصال به شبکه
                new_vm = find_vm(si, name)
                if new_vm:
                    flash(f'ماشین مجازی {name} با موفقیت ساخته شد', 'success')
                else:
                    flash('ماشین مجازی ساخته شد اما پیدا نشد', 'warning')
            else:
                flash('ساخت ماشین مجازی ناموفق بود', 'danger')
                
        except Exception as e:
            flash(f'خطا در ساخت VM: {e}', 'danger')
        
        return redirect(url_for('index'))
    
    # GET request
    templates = get_templates(si)
    datastores = get_datastore_info(si)
    networks = get_network_info(si)
    
    return render_template(
        'create_vm.html',
        templates=templates,
        datastores=datastores,
        networks=networks
    )

@app.route('/vm/<name>/power/<action>')
@login_required
def power_action(name, action):
    """عملیات روشن/خاموش/ریست"""
    si = get_esxi_connection()
    if not si:
        return redirect(url_for('login'))
    
    vm = find_vm(si, name)
    if not vm:
        flash('ماشین مجازی پیدا نشد', 'danger')
        return redirect(url_for('index'))
    
    try:
        if action == 'on':
            if vm.runtime.powerState == vim.VirtualMachinePowerState.poweredOff:
                task = vm.PowerOnVM_Task()
                if wait_for_task(task):
                    flash(f'{name} روشن شد', 'success')
        elif action == 'off':
            if vm.runtime.powerState == vim.VirtualMachinePowerState.poweredOn:
                task = vm.PowerOffVM_Task()
                if wait_for_task(task):
                    flash(f'{name} خاموش شد', 'success')
        elif action == 'reset':
            if vm.runtime.powerState == vim.VirtualMachinePowerState.poweredOn:
                task = vm.ResetVM_Task()
                if wait_for_task(task):
                    flash(f'{name} ریست شد', 'success')
        elif action == 'suspend':
            if vm.runtime.powerState == vim.VirtualMachinePowerState.poweredOn:
                task = vm.SuspendVM_Task()
                if wait_for_task(task):
                    flash(f'{name} معلق شد', 'success')
        elif action == 'shutdown':
            if vm.runtime.powerState == vim.VirtualMachinePowerState.poweredOn:
                vm.ShutdownGuest()
                flash(f'دستور خاموشی نرم به {name} ارسال شد', 'success')
        elif action == 'restart':
            if vm.runtime.powerState == vim.VirtualMachinePowerState.poweredOn:
                vm.RebootGuest()
                flash(f'دستور راهاندازی مجدد نرم به {name} ارسال شد', 'success')
    except Exception as e:
        flash(f'خطا: {e}', 'danger')
    
    return redirect(request.referrer or url_for('index'))

@app.route('/vm/<name>/delete', methods=['POST'])
@login_required
def delete_vm(name):
    """حذف VM"""
    si = get_esxi_connection()
    if not si:
        return redirect(url_for('login'))
    
    vm = find_vm(si, name)
    if not vm:
        flash('ماشین مجازی پیدا نشد', 'danger')
        return redirect(url_for('index'))
    
    try:
        # خاموش کردن اگر روشن است
        if vm.runtime.powerState == vim.VirtualMachinePowerState.poweredOn:
            task = vm.PowerOffVM_Task()
            wait_for_task(task)
        
        # حذف VM
        task = vm.Destroy_Task()
        if wait_for_task(task):
            flash(f'{name} با موفقیت حذف شد', 'success')
        else:
            flash('حذف ناموفق بود', 'danger')
    except Exception as e:
        flash(f'خطا در حذف: {e}', 'danger')
    
    return redirect(url_for('index'))

@app.route('/vm/<name>/edit', methods=['GET', 'POST'])
@login_required
def edit_vm(name):
    """ویرایش تنظیمات VM"""
    si = get_esxi_connection()
    if not si:
        return redirect(url_for('login'))
    
    vm = find_vm(si, name)
    if not vm:
        flash('ماشین مجازی پیدا نشد', 'danger')
        return redirect(url_for('index'))
    
    if request.method == 'POST':
        try:
            config_spec = vim.vm.ConfigSpec()
            
            # CPU
            if request.form.get('cpu_count'):
                config_spec.numCPUs = int(request.form['cpu_count'])
            
            # Memory
            if request.form.get('memory_mb'):
                config_spec.memoryMB = int(request.form['memory_mb'])
            
            # اعمال تغییرات
            task = vm.ReconfigVM_Task(config_spec)
            if wait_for_task(task):
                flash(f'تنظیمات {name} با موفقیت بهروزرسانی شد', 'success')
            else:
                flash('بهروزرسانی ناموفق بود', 'danger')
        except Exception as e:
            flash(f'خطا در ویرایش: {e}', 'danger')
        
        return redirect(url_for('vm_detail', name=name))
    
    details = get_vm_details(vm)
    return render_template('edit_vm.html', vm=details)

@app.route('/api/vms')
@login_required
def api_vms():
    """API برای دریافت لیست VM ها"""
    si = get_esxi_connection()
    if not si:
        return jsonify({'error': 'Not connected'}), 401
    
    vms = get_all_vms(si)
    vm_list = []
    for vm in vms:
        if not vm.config.template:
            vm_list.append(get_vm_details(vm))
    
    return jsonify(vm_list)

@app.route('/api/hosts')
@login_required
def api_hosts():
    """API برای دریافت اطلاعات هاست"""
    si = get_esxi_connection()
    if not si:
        return jsonify({'error': 'Not connected'}), 401
    
    hosts = get_host_info(si)
    return jsonify(hosts)

@app.route('/api/datastores')
@login_required
def api_datastores():
    """API برای دریافت اطلاعات Datastore"""
    si = get_esxi_connection()
    if not si:
        return jsonify({'error': 'Not connected'}), 401
    
    datastores = get_datastore_info(si)
    return jsonify(datastores)

# ---------- Error Handlers ----------
@app.errorhandler(404)
def not_found_error(error):
    return render_template('404.html'), 404

@app.errorhandler(500)
def internal_error(error):
    return render_template('500.html'), 500

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)