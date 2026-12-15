/*
 * TencentBlueKing is pleased to support the open source community by making
 * 蓝鲸智云 - PaaS 平台 (BlueKing - PaaS System) available.
 * Copyright (C) Tencent. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except
 * in compliance with the License. You may obtain a copy of the License at
 *
 *	http://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under
 * the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
 * either express or implied. See the License for the specific language governing permissions and
 * limitations under the License.
 *
 * We undertake not to change the open source license (MIT license) applicable
 * to the current version of the project delivered to anyone in the future.
 */

// Package config provides project config
package config

import "time"

// DefaultHookExecuteTimeout is the default time allowed for a pre-release hook.
const DefaultHookExecuteTimeout = 15 * time.Minute

// ProjectConfigReader is an interface for reading project config, it is used to
// avoid import "paasv1alpha1" package from here so that import cycle will not happen.
type ProjectConfigReader interface {
	// Process related methods
	GetMaxProcesses() int32
	GetProcMaxReplicas() int32
	GetProcDefaultCpuLimit() string
	GetProcDefaultMemLimit() string
	GetProcDefaultCpuRequest() string
	GetProcDefaultMemRequest() string

	// Platform related methods
	GetIngressClassName() string
	// GetCustomDomainIngressClassName returns the ingress class name for custom domain ingress
	GetCustomDomainIngressClassName() string
	IsAutoscalingEnabled() bool

	// Logging related methods
	// GetLegacyLogHostPath returns the host path for legacy app logging volume
	GetLegacyLogHostPath() string
	// GetMulModuleLogHostPath returns the host path for multi-module app logging volume
	GetMulModuleLogHostPath() string

	// GetHookExecuteTimeout returns the pre-release hook execution timeout.
	GetHookExecuteTimeout() time.Duration
}

// defaultConfig is a default implementation of ProjectConfigReader, it will be used
// as the default config if no other configs is set.
type defaultConfig struct{}

func (d defaultConfig) GetMaxProcesses() int32 {
	return 8
}

func (d defaultConfig) GetProcMaxReplicas() int32 {
	return 5
}

func (d defaultConfig) GetProcDefaultCpuLimit() string {
	return "4"
}

func (d defaultConfig) GetProcDefaultMemLimit() string {
	return "1Gi"
}

func (d defaultConfig) GetProcDefaultCpuRequest() string {
	return ""
}

func (d defaultConfig) GetProcDefaultMemRequest() string {
	return ""
}

func (d defaultConfig) GetIngressClassName() string {
	return "nginx"
}

// GetCustomDomainIngressClassName returns the ingress class name for custom domain ingress
func (d defaultConfig) GetCustomDomainIngressClassName() string {
	return d.GetIngressClassName()
}

func (d defaultConfig) IsAutoscalingEnabled() bool {
	return false
}

func (d defaultConfig) GetLegacyLogHostPath() string {
	return "/data/bkapp/logs"
}

func (d defaultConfig) GetMulModuleLogHostPath() string {
	return "/data/bkapp/v3logs"
}

func (d defaultConfig) GetHookExecuteTimeout() time.Duration {
	return DefaultHookExecuteTimeout
}

// Global global config instance
var Global ProjectConfigReader = defaultConfig{}

// SetConfig will set the Global by given cfg
func SetConfig(cfg ProjectConfigReader) {
	Global = cfg
}
